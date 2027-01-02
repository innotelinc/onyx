# Onyx — v0.5 "Quartz" build.
#
# Toolchain is repo-local (never touches the system):
#   make bootstrap   # downloads Go + protoc into .tools/
# Then gen/build/check/dev all work offline-ish from there.

SHELL := /bin/bash
TOOLS := $(CURDIR)/.tools
GO    := $(TOOLS)/go/bin/go
PROTOC := $(TOOLS)/protoc/bin/protoc
BIN   := $(CURDIR)/bin

export GOMODCACHE := $(TOOLS)/gomod
export GOCACHE    := $(TOOLS)/gocache
export GOPATH     := $(TOOLS)/gopath
export CARGO_HOME := $(TOOLS)/cargo
export RUSTUP_HOME := $(TOOLS)/rustup
export PATH       := $(TOOLS)/bin:$(TOOLS)/protoc/bin:$(TOOLS)/cargo/bin:$(PATH)
# tonic-build (services/storaged/build.rs) uses PROTOC to find protoc.
export PROTOC     := $(TOOLS)/protoc/bin/protoc

PREFIX ?= /usr/local
DESTDIR ?=
VERSION ?= 0.5.0-dev
COMMIT ?= unknown
GO_LDFLAGS := -X github.com/innotelinc/onyx/services/version.Version=$(VERSION) -X github.com/innotelinc/onyx/services/version.Commit=$(COMMIT)

.PHONY: bootstrap gen gen-check build check vet test e2e dev install image docker-build clean

## bootstrap — download repo-local Go + protoc toolchains and codegen plugins
bootstrap:
	@bash scripts/bootstrap-tools.sh

## gen — regenerate Go gRPC stubs from proto/ (the source of truth)
gen:
	@mkdir -p proto/gen/go
	@$(PROTOC) --proto_path=proto \
		--go_out=proto/gen/go --go_opt=module=github.com/innotelinc/onyx/proto/gen/go \
		--go-grpc_out=proto/gen/go --go-grpc_opt=module=github.com/innotelinc/onyx/proto/gen/go \
		proto/onyx/v1/*.proto
	@echo "generated Go stubs in proto/gen/go/"

## gen-check — fail when the committed stubs do not match proto/ (CI runs this)
# `make gen` cannot be the check: it rewrites the stubs, so a stale one is
# silently replaced and the run passes while the tree it checked was wrong. Only
# running it and asking whether anything changed proves the committed files are
# the generator's output.
gen-check: gen
	@git diff --quiet -- proto/gen || { \
		echo "proto/gen is out of date — run 'make gen' and commit the result"; \
		git diff --stat -- proto/gen; exit 1; }
	@echo "proto/gen matches proto/"

## build — compile all binaries into bin/
build: gen
	@mkdir -p $(BIN)
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-core ./services/core
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-api ./services/api
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-shared ./services/shared
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-snapd ./services/snapd
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-backupd ./services/backupd
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-vmm ./services/vmm
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-appd ./services/appd
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-ai ./services/ai
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-objectstore ./services/objectstore
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx-davd ./services/davd
	$(GO) build -trimpath -ldflags "$(GO_LDFLAGS)" -o $(BIN)/onyx ./sdk/go/cmd/onyx
	@cd services/storaged && cargo build --quiet
	@cp services/storaged/target/debug/onyx-storaged $(BIN)/onyx-storaged
	@cd services/privd && cargo build --quiet
	@cp services/privd/target/debug/onyx-privd $(BIN)/onyx-privd
	@echo "built: onyx-core onyx-api onyx-shared onyx-snapd onyx-backupd onyx-vmm onyx-appd onyx-ai onyx-objectstore onyx-davd onyx-storaged onyx-privd onyx (in bin/)"

## check — vet + test all Go and Rust code (+ the NPM provisioner check and the
## Prism UI / release-matrix scripts when node is present)
check: vet test
	@cd services/storaged && cargo test --quiet
	@cd services/privd && cargo test --quiet
	@python3 scripts/npm-proxy-hosts-check.py
	@if command -v node >/dev/null 2>&1; then node scripts/web-ui-check.js && node scripts/release-matrix-check.js; \
	else echo "node not found — skipping scripts/web-ui-check.js and scripts/release-matrix-check.js"; fi

## e2e — drive a *running* compose stack (app install, tiered bucket sync/evict)
## through the gateway; POOL_DEVICE=/dev/sdX or POOL_IMAGE=<file> (a loop device
## the harness creates and removes) adds the destructive pool flow.
## See scripts/e2e-stack.sh.
e2e:
	@bash scripts/e2e-stack.sh

vet:
	$(GO) vet ./...

test:
	$(GO) test ./...

## dev — build and start the control+data plane locally (sockets in .run/onyx)
dev: build
	@bash scripts/dev.sh start

## install — build and install the full stack as systemd services
## (users, dirs, units; see scripts/onyx-install --help). Use DESTDIR to stage
## files only, e.g.: make install DESTDIR=/tmp/stage
install: build
	@bash scripts/onyx-install --prefix $(PREFIX) $(if $(DESTDIR),--destdir $(DESTDIR))

## image — compose the bootable OSTree base image (needs root + debootstrap +
## ostree on a Debian 13 host; see base/compose.sh --help and base/manifest.json)
image: build
	@bash base/compose.sh

## docker-build — rebuild the compose images stamped with this checkout
##
## VERSION and COMMIT are compile-time build arguments, so an image built
## without them reports the development defaults (0.5.0-dev / unknown) no matter
## which commit it came from. This target reads both from git — the values a
## deployment should never have to remember — and builds one service at a time.
## Override for a release: make docker-build VERSION=v0.4.1
## One service only:        make docker-build SERVICES=onyx-api
docker-build:
	@bash scripts/docker-rebuild.sh $(SERVICES)

## clean — remove build artifacts, dev state and staged installs (keeps .tools/)
clean:
	rm -rf $(BIN) services/storaged/target services/privd/target .run