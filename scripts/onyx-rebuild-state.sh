#!/usr/bin/env bash
# onyx-rebuild-state.sh — save and restore the ONYX state that lives inside the
# LXC container root filesystem, around a container rebuild.
#
# `lxc rebuild <image> <container>` wipes the container root filesystem, which
# deletes:
#   * /opt/onyx/.env             deployment configuration and credentials
#   * /opt/onyx/data/            rclone catalog and Vault token directory
#   * /var/lib/docker/volumes/   every Docker named volume, including
#                                onyx-platform_onyx-objectstore-state (live
#                                buckets) and the platform sqlite state
# The saved LXC devices/config only keep the external mounts; they do not
# restore this state. Run this helper on the LXC host, from a checkout of this
# repository, before and after the rebuild.
#
# Usage:
#   scripts/onyx-rebuild-state.sh save    <backup-dir> [container]
#   scripts/onyx-rebuild-state.sh restore <backup-dir> [container]
#   scripts/onyx-rebuild-state.sh verify  <backup-dir> [container]
#
# container defaults to "onyx". Keep <backup-dir> on the host, outside the LXC
# container root filesystem, until restore and verification complete. It holds
# secrets and data, so the script creates it with mode 0700 and its files with
# mode 0600. `save` stops both ONYX compose stacks first so the volume copy is
# consistent and leaves them stopped. `restore` verifies checksums, stops
# Docker, replaces .env, /opt/onyx/data and /var/lib/docker/volumes, restarts
# Docker, and leaves the compose stacks stopped for setup.sh to start.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/onyx-rebuild-state.sh <save|restore|verify> <backup-dir> [container]

  save     Stop both ONYX compose stacks, then save /opt/onyx/.env,
           /opt/onyx/data and /var/lib/docker/volumes to <backup-dir> on the
           LXC host.
  restore  Verify and restore that state into a rebuilt container that already
           has Docker and /opt/onyx. Docker is stopped during the restore and
           restarted afterwards; compose stacks stay stopped for setup.sh.
  verify   Check the backup checksums and manifest without changing anything.

The container defaults to "onyx". Keep <backup-dir> on the host, outside the
container root filesystem, until the rebuild is verified. It contains secrets
and data; the script creates it with mode 0700 and its files with mode 0600.
EOF
}

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
log() { printf '>> %s\n' "$*"; }

ACTION="${1:-}"
BACKUP_DIR="${2:-}"
CONTAINER="${3:-onyx}"

case "$ACTION" in
  save|restore|verify) ;;
  -h|--help) usage; exit 0 ;;
  *) usage >&2; exit 2 ;;
esac

for tool in lxc tar sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || die "$tool is required on the LXC host"
done

[ -n "$BACKUP_DIR" ] || { usage >&2; exit 2; }
BACKUP_DIR="${BACKUP_DIR%/}"
case "$BACKUP_DIR" in
  /*) ;;
  *) BACKUP_DIR="$(pwd)/$BACKUP_DIR" ;;
esac
case "$BACKUP_DIR" in
  *"/containers/$CONTAINER/rootfs"*)
    die "backup-dir must not be inside the container root filesystem: $BACKUP_DIR"
    ;;
esac

REQUIRED_FILES=(opt_onyx.env opt_onyx_data.tar docker_volumes.tar volumes.txt manifest.txt SHA256SUMS)

verify_backup() {
  [ -d "$BACKUP_DIR" ] || die "backup directory not found: $BACKUP_DIR"
  local f
  for f in "${REQUIRED_FILES[@]}"; do
    [ -f "$BACKUP_DIR/$f" ] || die "missing backup file: $BACKUP_DIR/$f"
  done
  (cd "$BACKUP_DIR" && sha256sum -c SHA256SUMS >/dev/null) \
    || die "checksum verification failed in $BACKUP_DIR"
  tar -tf "$BACKUP_DIR/opt_onyx_data.tar" >/dev/null \
    || die "cannot read opt_onyx_data.tar in $BACKUP_DIR"
  tar -tf "$BACKUP_DIR/docker_volumes.tar" >/dev/null \
    || die "cannot read docker_volumes.tar in $BACKUP_DIR"
  log "backup checksums and archives verified: $BACKUP_DIR"
}

case "$ACTION" in
  verify)
    verify_backup
    cat "$BACKUP_DIR/manifest.txt"
    exit 0
    ;;

  save)
    lxc exec "$CONTAINER" -- true </dev/null >/dev/null 2>&1 \
      || die "container $CONTAINER is not running"
    [ ! -e "$BACKUP_DIR" ] \
      || die "backup directory already exists: $BACKUP_DIR (choose a new path)"
    lxc exec "$CONTAINER" -- bash -lc \
      'test -s /opt/onyx/.env && test -d /opt/onyx/data && test -d /var/lib/docker/volumes' \
      </dev/null >/dev/null 2>&1 \
      || die "$CONTAINER is missing /opt/onyx/.env, /opt/onyx/data or /var/lib/docker/volumes"

    install -d -m 0700 "$BACKUP_DIR"
    save_cleanup() {
      local rc=$?
      if [ "$rc" -ne 0 ]; then
        rm -rf "$BACKUP_DIR"
      fi
    }
    trap save_cleanup EXIT

    log "stopping both ONYX compose stacks in $CONTAINER"
    lxc exec "$CONTAINER" -- bash -lc '
      cd /opt/onyx || exit 1
      if [ -f compose.signara-backup.yml ]; then
        docker compose -f compose.signara-backup.yml down >/dev/null 2>&1 || true
      fi
      docker compose down >/dev/null 2>&1 || true
    ' </dev/null
    running="$(lxc exec "$CONTAINER" -- docker ps -q </dev/null | tr -d '\r' | grep -c . || true)"
    [ "$running" -eq 0 ] \
      || die "$running container(s) are still running in $CONTAINER; stop them before saving"

    log "saving /opt/onyx/.env"
    lxc file pull "$CONTAINER/opt/onyx/.env" "$BACKUP_DIR/opt_onyx.env"
    log "saving /opt/onyx/data"
    lxc exec "$CONTAINER" -- tar -C /opt/onyx -cf - data </dev/null \
      > "$BACKUP_DIR/opt_onyx_data.tar"
    log "saving Docker named volumes"
    lxc exec "$CONTAINER" -- tar -C /var/lib/docker --exclude='*.sock' -cf - volumes </dev/null \
      > "$BACKUP_DIR/docker_volumes.tar"
    lxc exec "$CONTAINER" -- docker volume ls -q </dev/null \
      | tr -d '\r' | sort > "$BACKUP_DIR/volumes.txt"
    chmod 0600 \
      "$BACKUP_DIR/opt_onyx.env" \
      "$BACKUP_DIR/opt_onyx_data.tar" \
      "$BACKUP_DIR/docker_volumes.tar" \
      "$BACKUP_DIR/volumes.txt"

    commit="$(lxc exec "$CONTAINER" -- git -C /opt/onyx rev-parse --short HEAD 2>/dev/null \
      </dev/null | tr -d '\r' || true)"
    pdfs="$(lxc exec "$CONTAINER" -- bash -lc 'find /var/lib/docker/volumes/onyx-platform_onyx-objectstore-state/_data/objects/signara-documents -name "*.pdf" 2>/dev/null | wc -l' \
      </dev/null | tr -d '\r' || true)"
    {
      echo "created_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
      echo "container=$CONTAINER"
      echo "onyx_commit=${commit:-unknown}"
      echo "volume_count=$(wc -l < "$BACKUP_DIR/volumes.txt" | tr -d ' ')"
      echo "objectstore_pdfs=${pdfs:-0}"
    } > "$BACKUP_DIR/manifest.txt"
    chmod 0600 "$BACKUP_DIR/manifest.txt"
    (cd "$BACKUP_DIR" && sha256sum \
      opt_onyx.env opt_onyx_data.tar docker_volumes.tar volumes.txt manifest.txt \
      > SHA256SUMS)
    chmod 0600 "$BACKUP_DIR/SHA256SUMS"

    verify_backup
    trap - EXIT
    log "saved .env, /opt/onyx/data and $(wc -l < "$BACKUP_DIR/volumes.txt") Docker volume(s) to $BACKUP_DIR"
    log "the ONYX stacks are stopped; rebuild the container, then run restore before setup.sh"
    ;;

  restore)
    verify_backup
    lxc exec "$CONTAINER" -- true </dev/null >/dev/null 2>&1 \
      || die "container $CONTAINER is not running"
    lxc exec "$CONTAINER" -- bash -lc \
      'command -v docker >/dev/null 2>&1 && [ -d /opt/onyx ] && [ -f /opt/onyx/setup.sh ]' \
      </dev/null >/dev/null 2>&1 \
      || die "prepare the rebuilt container first: install Docker and clone the ONYX repository at /opt/onyx"

    log "stopping compose stacks and Docker in $CONTAINER"
    lxc exec "$CONTAINER" -- bash -lc '
      cd /opt/onyx || exit 1
      if [ -f compose.signara-backup.yml ]; then
        docker compose -f compose.signara-backup.yml down >/dev/null 2>&1 || true
      fi
      docker compose down >/dev/null 2>&1 || true
      systemctl stop docker.socket docker containerd 2>/dev/null || true
      for i in $(seq 1 20); do
        if ! pgrep -x dockerd >/dev/null 2>&1; then break; fi
        sleep 1
      done
    ' </dev/null

    log "restoring /opt/onyx/.env"
    lxc file push --mode=0600 "$BACKUP_DIR/opt_onyx.env" "$CONTAINER/opt/onyx/.env"
    log "restoring /opt/onyx/data"
    lxc exec "$CONTAINER" -- bash -lc 'rm -rf /opt/onyx/data && tar -C /opt/onyx -xf -' \
      < "$BACKUP_DIR/opt_onyx_data.tar"
    log "restoring Docker named volumes"
    lxc exec "$CONTAINER" -- bash -lc \
      'set -e; rm -rf /var/lib/docker/volumes; mkdir -p /var/lib/docker; tar -C /var/lib/docker -xf -' \
      < "$BACKUP_DIR/docker_volumes.tar"
    lxc exec "$CONTAINER" -- bash -lc '
      set -e
      systemctl start containerd docker
      for i in $(seq 1 30); do
        if docker info >/dev/null 2>&1; then exit 0; fi
        sleep 1
      done
      docker info >&2
      exit 1
    ' </dev/null

    expected="$(tr -d '\r' < "$BACKUP_DIR/volumes.txt" | sort)"
    actual="$(lxc exec "$CONTAINER" -- docker volume ls -q </dev/null | tr -d '\r' | sort)"
    if [ "$actual" != "$expected" ]; then
      echo "restored Docker volumes do not match the backup:" >&2
      diff -u <(printf '%s\n' "$expected") <(printf '%s\n' "$actual") >&2 || true
      exit 1
    fi

    log "restored .env, /opt/onyx/data and $(wc -l < "$BACKUP_DIR/volumes.txt") Docker volume(s)"
    log "Docker is running and the compose stacks are stopped; start them with setup.sh."
    printf "    lxc exec %s -- bash -lc 'cd /opt/onyx && ./setup.sh --no-build --skip-auth'\n" "$CONTAINER"
    ;;
esac
