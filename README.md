<div align="center">

[![License: AGPL-3.0-or-later](https://img.shields.io/badge/license-AGPL--3.0--or--later-brightgreen.svg)](LICENSE)


# 🗄️ ONYX — Online Storage System

**The NAS and infrastructure platform that replaces TrueNAS and ZimaOS — storage, virtualization, object storage, backup, and app hosting in one self-hosted stack.**

ONYX is a lightweight, privacy-first NAS *and* infrastructure platform for hardware you
already own — a mini-PC, a server, an old laptop. Enterprise-grade storage safety
(Btrfs snapshots, checksums, scrubs), CasaOS/ZimaOS-level app and VM hosting, and a calm,
keyboard-first interface (the shared *Unity* theme) — in a stack that boots in under a
minute and idles under 512 MB RAM.

[![CI](https://github.com/innotelinc/onyx/actions/workflows/ci.yml/badge.svg)](https://github.com/innotelinc/onyx/actions/workflows/ci.yml)
[![Conformity](https://github.com/innotelinc/onyx/actions/workflows/conform.yml/badge.svg)](https://github.com/innotelinc/onyx/actions/workflows/conform.yml)
[![Release](https://github.com/innotelinc/onyx/actions/workflows/release.yml/badge.svg)](https://github.com/innotelinc/onyx/actions/workflows/release.yml)
[![Pages](https://github.com/innotelinc/onyx/actions/workflows/pages.yml/badge.svg)](https://github.com/innotelinc/onyx/actions/workflows/pages.yml)
[![Latest release](https://img.shields.io/github/v/release/innotelinc/onyx?color=18181b)](https://innotelinc.github.io/onyx/releases)
[![Theme: Unity](https://img.shields.io/badge/theme-Unity-6366f1)](https://github.com/innotelinc/innotel-platform-stack/blob/main/standards/unity/README.md)

</div>

---

## Why ONYX

| Problem | ONYX answer |
| --- | --- |
| Storage split across NAS + object store + backup tools | One platform: storage, virtualization, object storage, backup, and app hosting |
| TrueNAS / ZimaOS lock-in | Fully self-hosted, open, replaceable; no vendor appliance required |
| Identity per-service password stores | Cerulean Authentik-first where applicable; disable a user and their storage access dies |
| Secrets committed to .env or repos | Cerulean Vault is the only secrets store; .env carries derived references and is gitignored |
| App hosting is a separate concern | ONYX is storage + virtualization + app hosting in one stack |

> **About ONYX** — the *Online Storage System*: a next-generation storage and
> infrastructure platform that replaces TrueNAS and ZimaOS. Enterprise-grade storage,
> virtualization, S3-compatible object storage, backup management, cloud synchronization
> and application hosting in one self-hosted stack — SSO everywhere via Cerulean
> Authentik, safe by default with Btrfs snapshots and atomic A/B rollback, and no cloud
> account required. Currently at **v0.5 "Quartz"**: the control/data plane, the Unity console,
> user/share permission metadata, snapshots, backup jobs and SMART-backed device health are
> shipped, together with the app store and container runtime, virtual machines on
> libvirt/KVM, the full share-protocol surface (SMB, NFS, FTP, SFTP, WebDAV, rsync) and
> S3-compatible object storage with hybrid-cloud tiering, plus the v0.5 intelligence
> surfaces: the AI Storage Advisor, Backup Intelligence, audit reporting and pool-wide search.
>
> **Landing page:** [innotelinc.github.io/onyx](https://innotelinc.github.io/onyx) ·
> **Design docs:** [innotelinc.github.io/onyx/docs](https://innotelinc.github.io/onyx/docs)

---

## Services

Primary domain: `onyx.innotel.us`

| Service | URL | Backed by |
|---------|-----|-----------|
| Console (web UI) | `https://onyx.innotel.us` | `onyx-web` — the Unity console (overview, files, storage, snapshots, backups, apps, VMs, shares, objects, users, audit) |
| API gateway | `https://api.onyx.innotel.us` | `onyx-api` — health at `/healthz`, status at `/api/v1/system/status` |
| Identity / SSO | `https://auth.onyx.innotel.us` | Cerulean Authentik (shared; also served as `auth.cerulean.innotel.us`) |
| Storage (S3-compatible) | `https://storage.onyx.innotel.us` | `onyx-objectstore` (S3 endpoint — every request needs credentials; buckets are local, cloud-primary or tiered to a remote) |
| Backup | `https://backup.onyx.innotel.us` | `onyx-backupd` — health at `/healthz`, jobs at `/api/v1/backups` |
| Admin | `https://admin.onyx.innotel.us` | **reserved** — no admin surface yet; the host exists so its certificate and edge wiring are ready |

All traffic terminates TLS at **Nginx Proxy Manager**, which is provisioned
automatically by `setup.sh` (via `scripts/npm-proxy-hosts.py`) with a
Let's Encrypt **wildcard certificate** for `*.onyx.innotel.us` and the apex
`onyx.innotel.us`, issued through
a **TSIG (RFC 2136) DNS-01 challenge** against your DNS server — the same
pattern used across the innotelinc platform projects.

The `api` and `backup` hosts sit behind the NPM Basic Auth Access List
`onyx-api-basic-auth` (user `onyx-api`). The console asks for that login, and
`onyx-backup-run` reads it from `/etc/onyx/onyx-api-auth.conf`. On the first run
set `NPM_API_BASIC_AUTH_PASSWORD` in `.env`; later runs keep the password
stored in NPM. The script also merges the API CORS preflight rule for
`https://$DOMAIN` into the `api` host's advanced config and keeps operator and
device-trust directives intact.

## Platform stack

- **Identity:** Cerulean Authentik — OIDC/SSO for every
  service (`auth.onyx.innotel.us`); `scripts/provision-authentik.sh` creates
  the ONYX application + OAuth2 provider automatically.
- **Reverse proxy:** Nginx Proxy Manager, provisioned via its API —
  wildcard cert, proxy hosts for the console at the apex and every subdomain,
  WebSocket support. The old `app.onyx.innotel.us` host is kept as a 301 to the apex.
- **Runtime:** every service is containerized (Docker); the appliance image
  (`base/`) still ships the native systemd deployment for bare metal.
- **Storage core:** Btrfs pools, snapshots, backups, hotplug device handling,
  share generation (SMB/NFS/FTP/SFTP/WebDAV/Rsync from one logical model).
- **Platform services:** virtualization (`onyx-vmm`), container management
  (`onyx-appd`), object storage + hybrid cloud (`onyx-objectstore`), AI Storage
  Advisor + Backup Intelligence (`onyx-ai`).
- **CI/CD:** GitHub Actions builds, checks, and publishes container images to
  GHCR and attaches release artifacts to every tagged build.
- **Device trust (optional):** passkeys via Authentik plus an mTLS client-cert
  gate on `app`/`admin` — `DEVICE_TRUST=off|local|cerulean` chooses between
  off, an ONYX-run device CA (standalone), or the **Cerulean** control plane
  (certificate issuance from its dashboard/MDM, remote NPM edge) —
  docs/design/11 §10.
- **Cerulean Vault secrets (runtime):** `S3_*` and `CERULEAN_API_TOKEN` are read
  from Cerulean Vault (KV v2) — `vault://cerulean/onyx#<KEY>`, resolved at
  startup by the shared Go client in `services/vault/`. It is the platform's
  only secret store: moving a value in `.env` needs no code change, and
  `GET /api/v1/system/status` reports SecretOps health (`vault:`). The legacy
  Infisical profile, its setup scripts and the `infisical://` resolver have been
  removed.
- **Landing page:** [`web/landing/`](web/landing/) — static, Unity-styled
  project page published to <https://innotelinc.github.io/onyx/> by
  [`.github/workflows/pages.yml`](.github/workflows/pages.yml).
- **Design-doc site:** the eleven documents in [`docs/design/`](docs/design/)
  render as a MkDocs Material site at
  <https://innotelinc.github.io/onyx/docs/> (same Pages deploy;
  [`mkdocs.yml`](mkdocs.yml) is presentation-only — the docs directory stays
  the source of truth).

## Key properties

- ⚡ Boots in under a minute, idles under 512 MB RAM
- 🔒 Safe by default: snapshots on, atomic A/B updates with auto-rollback, no
  protocols exposed until you enable them
- 📁 SMB, NFS, FTP, SFTP, WebDAV, and Rsync from one logical share model
- 🧩 Modular: small, single-purpose services (Go + Rust) behind one typed API
- 🏠 SSO everywhere via Cerulean Authentik (OIDC), no cloud account required
- 🤖 AI Storage Advisor + Backup Intelligence, local-first (or BYO-key remote)
- 🗄️ S3-compatible object storage + hybrid cloud sync (`onyx-objectstore`)
- 🔄 Automated releases: GHCR images + tarball artifacts on every tag

## Design documents

The full specification lives in [`docs/design/`](docs/design/README.md) —
eleven documents covering product vision, architecture, the Unity design
system, backend services, storage, API, security, user management, the app
ecosystem, installer/update design, and the new **platform & cloud layer**
(`11-platform-and-cloud.md`: Authentik, NPM provisioning, wildcard TSIG certs,
subdomain routing, Dockerized deployment, virtualization, container
management, AI advisor, object storage + hybrid cloud).

## Status

**Phase: v0.5 "Quartz" — the intelligence release is shipped.** The appliance
skeleton is complete and installable: `onyx-core` (Go control plane),
`onyx-api` (HTTP gateway), `onyx-shared` (Go share manager), `onyx-storaged` +
`onyx-privd` (Rust data plane), and the `onyx` CLI, wired together via gRPC
over unix sockets (`proto/` as the source of truth), shipped as systemd
services by [`scripts/onyx-install`](scripts/onyx-install). The bootable OSTree
base image (`base/`) composes a Debian Trixie rootfs with the onyx stack, a
kernel, and a bootloader with A/B rollback.

On top of that, the **platform layer** is in place:

- `docker/` + `docker-compose.yml` — every daemon containerized. Authentik and NPM
  are **external by default** (shared platform services): `AUTHENTIK_MODE=remote`
  points at the shared Cerulean Authentik behind `auth.onyx.innotel.us` (the
  `ONYX Platform` OIDC provider is registered there — see `.env` for the client
  id/secret). Set `AUTHENTIK_MODE=local` or `NPM_MODE=local` in `.env` to start
  bundled replacements as Compose profiles instead.
- [`setup.sh`](setup.sh) — one-command deploy: env generation, `docker compose
  up`, Authentik bootstrap + ONYX OIDC provider, then NPM provisioning
  (wildcard `*.onyx.innotel.us` cert via TSIG, six proxy hosts).
- [`scripts/npm-proxy-hosts.py`](scripts/npm-proxy-hosts.py) — NPM API client:
  login, wildcard certificate request (Let's Encrypt DNS-01 over RFC 2136),
  the `onyx-api-basic-auth` Access List and API CORS preflight config, and
  idempotent proxy-host create/update for every subdomain.
- `.github/workflows/` — CI (bootstrap → vet → test → build) and release
  (tagged builds publish GHCR images and attach tarball + checksum artifacts).
- Platform daemons (`onyx-snapd`, `onyx-backupd`, `onyx-vmm`, `onyx-appd`,
  `onyx-davd`, `onyx-ai`, `onyx-objectstore`) with proto contracts — see
  [`services/README.md`](services/README.md).

The v0.2 Flint and v0.3 Obsidian foundations are integrated: the Unity console reads
the versioned API, user roles and share grants persist without storing credentials,
snapshots survive restarts, backup jobs retain history, and the API exposes rollback,
recovery reports, and SMART-backed device health.

**v0.5 Quartz** adds the intelligence surfaces. `onyx-ai` reviews pool telemetry
and the backup report and returns deterministic findings, a 0..1 health score and
a narrative, with an optional local or BYO-key model that can rewrite the prose
(never the findings). The console's **Advisor** page shows both readings, and
the audit report and advanced search now have their own surfaces. v0.4 Jade
remains underneath: apps from the store run as containers (`onyx-appd`),
virtual machines run on libvirt/KVM with their disks on the pool (`onyx-vmm`),
shares speak SMB, NFS, FTP, SFTP, WebDAV and rsync, and `onyx-objectstore`
serves S3 buckets that are local, cloud-primary or tiered to a remote — see
[docs/design/11](docs/design/11-platform-and-cloud.md). See
[CHANGELOG.md](CHANGELOG.md).

## Quick start (Docker platform)

```bash
cp .env.example .env        # edit: DOMAIN, NPM creds + API login, TSIG key, Authentik secrets
./setup.sh                  # compose up → Authentik bootstrap → NPM provision
```

`.env` is gitignored and carries this deployment's credentials — **never commit
it**, and never paste its values into an issue, a commit message or a doc.
`.env.example` is the tracked template; production values belong in Cerulean
Vault, referenced as `vault://<mount>/<path>#<key>` and resolved at startup.

`setup.sh` is idempotent: safe to re-run; it prints the final URL table
(the console at `onyx.innotel.us`, plus `api`/`auth`/`storage`/`backup`/`admin`).

### Authentik and NPM modes

ONYX uses shared platform services by default. Authentik and NPM are **not started**
by the base Compose file — point at the external instances via `AUTHENTIK_URL` and
`NPM_BASE_URL`. For a shared/external NPM that `setup.sh` should still manage
(wildcard cert reuse, Access List, API CORS preflight and proxy hosts) without
starting the bundled NPM profile, set `NPM_MODE=external`. `NPM_MODE=cerulean`
skips NPM provisioning because the Cerulean-managed edge owns it. To run local
replacements instead:

```bash
AUTHENTIK_MODE=local NPM_MODE=local ./setup.sh
# or edit .env: AUTHENTIK_MODE=local, NPM_MODE=local
```

Local mode starts Authentik (server + worker + postgres + redis) and NPM (with
MariaDB + backup-ui) as Compose profiles. Do not enable the local profile when
another Innotel stack already owns these services; use `NPM_MODE=external` with
that edge's `NPM_BASE_URL`, `NPM_EMAIL` and `NPM_PASSWORD` instead.

## Rebuilding the LXC container

`lxc rebuild <image> onyx` wipes the container root filesystem. That removes
`/opt/onyx/.env`, `/opt/onyx/data` and Docker's named volumes — including
`onyx-platform_onyx-objectstore-state`, which holds live buckets, and the
platform SQLite state. The saved LXC config and its disk devices stay in place,
but they do not restore that state.

`scripts/onyx-rebuild-state.sh` saves and restores those three pieces. The
runbook below runs on the LXC host, copies the helper from the running
container, saves the fresh-rootfs network/Docker files and the LXC config in
`$BACKUP`, and keeps the backup outside the container root filesystem:

```bash
# 1. On the LXC host: copy the helper and fresh-rootfs files, then save state.
BACKUP="/root/onyx-rebuild-state-$(date -u +%Y%m%dT%H%M%SZ)"
sudo install -d -m 0700 "$BACKUP" "$BACKUP/prep"
sudo lxc file pull onyx/opt/onyx/scripts/onyx-rebuild-state.sh /root/onyx-rebuild-state.sh
sudo chmod 0700 /root/onyx-rebuild-state.sh
sudo lxc config show onyx | sudo tee "$BACKUP/onyx-lxc-config.yaml" >/dev/null
sudo lxc file pull onyx/etc/netplan/99-static.yaml "$BACKUP/prep/99-static.yaml"
sudo lxc file pull onyx/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg "$BACKUP/prep/99-disable-network-config.cfg"
sudo lxc file pull onyx/etc/apt/sources.list.d/docker.list "$BACKUP/prep/docker.list"
sudo lxc file pull onyx/etc/apt/keyrings/docker.asc "$BACKUP/prep/docker.asc"
sudo lxc file pull onyx/etc/apt/sources.list.d/ubuntu.sources "$BACKUP/prep/ubuntu.sources"
sudo chmod 0600 "$BACKUP/onyx-lxc-config.yaml" \
  "$BACKUP/prep/99-static.yaml" \
  "$BACKUP/prep/99-disable-network-config.cfg" \
  "$BACKUP/prep/docker.list" \
  "$BACKUP/prep/docker.asc" \
  "$BACKUP/prep/ubuntu.sources"
sudo /root/onyx-rebuild-state.sh save "$BACKUP/state" onyx

# 2. Stop the container and rebuild the rootfs. The helper leaves the ONYX
#    compose stacks stopped; the saved server config and disk devices stay.
sudo lxc stop onyx
sudo lxc rebuild u2404 onyx

# 3. Start the fresh container.
sudo lxc start onyx

# 4. Prepare the fresh rootfs from the files saved in step 1.
sudo lxc exec onyx -- mkdir -p /etc/apt/keyrings
sudo lxc file push --mode=0600 "$BACKUP/prep/99-static.yaml" onyx/etc/netplan/99-static.yaml
sudo lxc file push --mode=0644 "$BACKUP/prep/99-disable-network-config.cfg" onyx/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
sudo lxc file push --mode=0644 "$BACKUP/prep/docker.list" onyx/etc/apt/sources.list.d/docker.list
sudo lxc file push --mode=0644 "$BACKUP/prep/docker.asc" onyx/etc/apt/keyrings/docker.asc
sudo lxc file push --mode=0644 "$BACKUP/prep/ubuntu.sources" onyx/etc/apt/sources.list.d/ubuntu.sources
sudo lxc exec onyx -- bash -lc 'netplan apply || true'
sudo lxc exec onyx -- bash -lc 'ip -4 -o addr show scope global; ip route'
sudo lxc exec onyx -- bash -lc 'export DEBIAN_FRONTEND=noninteractive; apt-get update && apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin'
sudo lxc exec onyx -- git clone https://github.com/innotelinc/onyx.git /opt/onyx
sudo lxc exec onyx -- bash -lc 'docker version && docker compose version && git -C /opt/onyx log -1'

# 5. Restore the saved application state from the host.
sudo /root/onyx-rebuild-state.sh restore "$BACKUP/state" onyx

# 6. Start the restored stack (the helper leaves compose stopped).
sudo lxc exec onyx -- bash -lc 'cd /opt/onyx && ./setup.sh --no-build --skip-auth'

# 7. Verify, then remove the backup, saved config, prep files and helper.
sudo /root/onyx-rebuild-state.sh verify "$BACKUP/state" onyx
sudo rm -rf "$BACKUP" /root/onyx-rebuild-state.sh
```

On a fresh Ubuntu 24.04 rootfs, `netplan apply` can print a `udevadm` warning
after applying the static address; step 4 shows the address and route, and
`apt-get update` fails if networking is not up.

`save` stops `compose.signara-backup.yml` (when present) and the main compose
stack so the Docker named volumes are copied consistently, then leaves them
stopped. `restore` verifies `SHA256SUMS`, archive readability and backup file
modes before touching the container, requires Docker and `/opt/onyx` to exist in
the rebuilt container, and stops Docker; it fails if `dockerd` is still running.
It stages and validates `.env`, `/opt/onyx/data` and `/var/lib/docker/volumes`
before replacing the live paths, rolls back on a rename failure, restarts
Docker, and checks that `.env` matches the backup, `/opt/onyx/data` exists and
the restored volume names match the backup. It does not start the compose
stacks. The backup directory is created mode `0700` with mode `0600` files. Keep
it on the host until the rebuild and verification complete. The helper saves
application state only; the runbook saves and reapplies the fresh-rootfs files
under `$BACKUP/prep` before `restore`.

## Building and running (dev, native)

```bash
make bootstrap   # repo-local Go + protoc toolchain into .tools/ (no system installs)
make build       # compiles everything into bin/
scripts/dev.sh start   # unix sockets under .run/onyx, HTTP gateway on 127.0.0.1:8080
bin/onyx status        # CLI → API → core → shared → storaged → privd (all SERVING)
bin/onyx version       # release, API namespace, and build metadata
scripts/dev.sh stop
```

## Versioning

The release version is defined once in `services/version` and injected into every
Go binary at build time. Development builds use `0.5.0-dev`; release builds should
pass the tag and commit explicitly, for example:

```bash
make build VERSION=0.5.0 COMMIT=$(git rev-parse HEAD)
```

Container builds read the same values — `VERSION` and `COMMIT` are build
arguments on every image. Pass them yourself:

```bash
VERSION=0.5.0 COMMIT=$(git rev-parse HEAD) docker compose build
```

or let the checkout answer for itself, which is what a deployment should do:

```bash
make docker-build                  # VERSION=$(git describe)  COMMIT=$(git rev-parse --short HEAD)
bash scripts/docker-rebuild.sh     # the same, where make is not installed (the deploy host has no make)
```

Both daemon families report it: the Go services through `-ldflags`, and the Rust
data-plane daemons (`onyx-privd`, `onyx-storaged`) through `ONYX_VERSION` at
compile time. Omitting `VERSION` leaves the development `0.5.0-dev` in place — a
stack built without it says so on the status page instead of claiming the
release number.

Both values are baked at compile time, so changing them rebuilds the layer that
compiles each Go daemon. That is the cost of an honest stamp: the version cannot
be corrected after the fact without rebuilding.

The REST surface remains `/api/v1`: additive changes stay in v1, while breaking
changes require a new major API namespace. `GET /api/v1/system/version` exposes
the release version, API namespace, codename, and commit.

## What works today

```bash
bin/onyx pool list        # discover Btrfs pools (via onyx-privd)
bin/onyx pool show photos
bin/onyx device list      # every detected drive (USB, SATA, SSD — incl. hotplug removals)
bin/onyx device show usb-data   # incl. SMART health + temperature
bin/onyx device attach sda3   # mount a drive and expose it as a share
bin/onyx device detach usb-data
bin/onyx events          # device audit trail (attach/detach/health/error)
bin/onyx events --stream # tail live hotplug events as they happen
bin/onyx share create media /mnt/onyx/pool1/@data/media --smb --nfs --readonly
bin/onyx share list
bin/onyx share show media
bin/onyx share delete media
```

**Hotplug drives are handled automatically.** `onyx-storaged` listens on the
kernel's uevent netlink socket (the same feed udev uses — no daemon, no
polling) plus `lsblk` (through `onyx-privd`); the moment a drive appears it is
mounted under `/mnt/onyx/` and right away exposed as an SMB+NFS share —
`onyx share list` shows it live almost instantly, and unplugging detects the
removal, unmounts it, and removes the share. A slow periodic scan (5 s) is
kept as a safety net. Removable devices (USB/SD) auto-attach by default;
hotplugged internal drives attach with `onyx device attach`. Call
`scripts/hotplug-demo.sh` for a scripted plug/unplug lifecycle demo.

**Generating shares actually writes real daemon config.** Every share mutation
runs the full pipeline: `onyx-core` renders the complete `smb.conf` (global +
every SMB share) and `exports` (unique fsids) via `onyx-shared`'s `RenderAll`,
`onyx-privd` writes changed files atomically (default `/etc/onyx/conf.d/`),
and reloads the affected daemons — `testparm` validation first, then
`systemctl reload smbd`; NFS via `exportfs -ra`. It is change-guarded: an
unchanged share set rewrites nothing, and a failed reload always retries.

## Installing on a real host (systemd)

The same skeleton installs as proper systemd services — per-service
unprivileged users, sockets in `/run/onyx`, state in `/var/lib/onyx/*`,
generated daemon config in `/etc/onyx/conf.d` (see [`deploy/`](deploy/README.md)
for the unit graph and runtime layout):

```bash
sudo scripts/onyx-install            # build → users → dirs → units → enable+start
scripts/onyx-install --destdir /tmp/stage   # stage files only (packaging/tests)
sudo scripts/onyx-install --uninstall       # stop, disable, remove
```

Only `onyx-privd` runs as root — it is the single privilege boundary; every
other daemon is sandboxed (`NoNewPrivileges`, strict filesystem policy). The
API gateway binds `127.0.0.1` by default, so **nothing is exposed to the
network until you deliberately change it**. Optional serving daemons (samba,
nfs-kernel-server, smartmontools, btrfs-progs) are the host's packages, not
onyx's: `sudo scripts/onyx-install --install-deps` installs them.

## License

ONYX is dual-licensed per the design (docs/design/01 §8): the core OS
(root `LICENSE`) is **AGPL-3.0**; the SDK under `sdk/` (`sdk/LICENSE`) is
**Apache-2.0**. No third-party author attributions are asserted; the project
is owned by its operators.

## Repo layout

```
base/          OSTree image definition (compose scaffold: manifest + compose.sh + seed)
deploy/        systemd units + tmpfiles for the running system
docker/        per-service Dockerfiles for the containerized platform
services/      onyx-api, onyx-core, onyx-shared, onyx-snapd, onyx-backupd, onyx-vmm,
               onyx-appd, onyx-ai, onyx-objectstore (Go) · onyx-storaged, onyx-privd (Rust)
proto/         gRPC contracts (source of truth) + generated stubs
web/           landing page (GitHub Pages) · Unity theme assets
sdk/           onyx-sdk Go client + onyx CLI, Apache-2.0 (TS client planned)
installer/     ISO + SBC image design; the script installer lives in scripts/
scripts/       bootstrap, local dev runner, onyx-install, onyx-rebuild-state.sh,
               npm-proxy-hosts.py, provision-authentik.sh
.github/       CI + release workflows (GHCR images, release artifacts)
.tools/        repo-local toolchain (git-ignored)
docs/          design docs (+ MkDocs Material site, published to Pages) · RFCs
```

## 🏛️ Platform stack

ONYX is the ecosystem's **StorageOps** platform — file/object storage, backups, snapshots, and NAS features in the
[**Innotel Platform Stack**](https://github.com/innotelinc/innotel-platform-stack) — the
canonical single-responsibility architecture where Authentik owns identity, Cerulean Vault owns
secrets, Cerulean owns trust, ONYX owns storage, Magnate owns revenue, NPM Edge owns the edge, and every other
platform is a business function that consumes them. See
[docs/stack.md](docs/stack.md) for this platform's owns/consumes boundaries and its
Cerulean Vault secret setup.
