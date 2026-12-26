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
# restore this state. Run this helper on the LXC host, before and after the
# rebuild.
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
# Docker, stages and validates .env, /opt/onyx/data and /var/lib/docker/volumes
# before swapping them in, restarts Docker, and leaves the compose stacks
# stopped for setup.sh to start.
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

for tool in lxc tar sha256sum stat; do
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
  local f mode
  mode="$(stat -c '%a' "$BACKUP_DIR")"
  [ "$mode" = "700" ] \
    || die "backup directory must have mode 0700 (is $mode): $BACKUP_DIR"
  for f in "${REQUIRED_FILES[@]}"; do
    [ -f "$BACKUP_DIR/$f" ] || die "missing backup file: $BACKUP_DIR/$f"
    mode="$(stat -c '%a' "$BACKUP_DIR/$f")"
    [ "$mode" = "600" ] \
      || die "backup file must have mode 0600 (is $mode): $BACKUP_DIR/$f"
  done
  (cd "$BACKUP_DIR" && sha256sum -c SHA256SUMS >/dev/null) \
    || die "checksum verification failed in $BACKUP_DIR"
  tar -tf "$BACKUP_DIR/opt_onyx_data.tar" >/dev/null \
    || die "cannot read opt_onyx_data.tar in $BACKUP_DIR"
  tar -tf "$BACKUP_DIR/docker_volumes.tar" >/dev/null \
    || die "cannot read docker_volumes.tar in $BACKUP_DIR"
  log "backup checksums, permissions and archives verified: $BACKUP_DIR"
}

stop_compose_stacks() {
  lxc exec "$CONTAINER" -- bash -lc '
    cd /opt/onyx || exit 1
    if [ -f compose.signara-backup.yml ]; then
      docker compose -f compose.signara-backup.yml down >/dev/null 2>&1 || true
    fi
    docker compose down >/dev/null 2>&1 || true
  ' </dev/null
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
    stop_compose_stacks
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
    pdfs="$(lxc exec "$CONTAINER" -- bash -lc '
      shopt -s nullglob
      dirs=(/var/lib/docker/volumes/*_onyx-objectstore-state/_data/objects)
      if [ "${#dirs[@]}" -eq 0 ]; then
        echo 0
      else
        find "${dirs[@]}" -type f -name "*.pdf" 2>/dev/null | wc -l
      fi
    ' </dev/null | tr -d '\r ' || true)"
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

    restore_cleanup() {
      lxc exec "$CONTAINER" -- bash -lc \
        'rm -rf /opt/onyx/.onyx-restore-data /opt/onyx/.onyx-restore.env /var/lib/docker/.onyx-restore-volumes' \
        </dev/null >/dev/null 2>&1 || true
    }
    trap restore_cleanup EXIT

    log "stopping compose stacks and Docker in $CONTAINER"
    stop_compose_stacks
    lxc exec "$CONTAINER" -- bash -lc '
      systemctl stop docker.socket docker containerd 2>/dev/null || true
      for i in $(seq 1 20); do
        if ! pgrep -x dockerd >/dev/null 2>&1; then break; fi
        sleep 1
      done
      if pgrep -x dockerd >/dev/null 2>&1; then
        echo "dockerd did not stop in this container; refusing to replace /var/lib/docker/volumes" >&2
        exit 1
      fi
    ' </dev/null \
      || die "Docker did not stop in $CONTAINER; live state was not changed"

    log "staging restored state in $CONTAINER"
    lxc exec "$CONTAINER" -- bash -lc '
      set -e
      rm -rf /opt/onyx/.onyx-restore-data /var/lib/docker/.onyx-restore-volumes
      rm -f /opt/onyx/.onyx-restore.env
      mkdir -p /opt/onyx/.onyx-restore-data /var/lib/docker/.onyx-restore-volumes
    ' </dev/null
    lxc file push --mode=0600 "$BACKUP_DIR/opt_onyx.env" "$CONTAINER/opt/onyx/.onyx-restore.env"
    lxc exec "$CONTAINER" -- tar -C /opt/onyx/.onyx-restore-data -xf - \
      < "$BACKUP_DIR/opt_onyx_data.tar"
    lxc exec "$CONTAINER" -- tar -C /var/lib/docker/.onyx-restore-volumes -xf - \
      < "$BACKUP_DIR/docker_volumes.tar"
    lxc exec "$CONTAINER" -- bash -lc '
      test -s /opt/onyx/.onyx-restore.env &&
      test -d /opt/onyx/.onyx-restore-data/data &&
      test -d /var/lib/docker/.onyx-restore-volumes/volumes
    ' </dev/null >/dev/null 2>&1 \
      || die "staged restore failed validation in $CONTAINER; live state is unchanged"

    log "replacing /opt/onyx/.env, /opt/onyx/data and Docker named volumes"
    lxc exec "$CONTAINER" -- bash -lc '
      set -e
      data_live=/opt/onyx/data
      data_old=/opt/onyx/.onyx-old-data
      data_stage=/opt/onyx/.onyx-restore-data/data
      env_live=/opt/onyx/.env
      env_old=/opt/onyx/.onyx-old-env
      env_stage=/opt/onyx/.onyx-restore.env
      vol_live=/var/lib/docker/volumes
      vol_old=/var/lib/docker/.onyx-old-volumes
      vol_stage=/var/lib/docker/.onyx-restore-volumes/volumes
      data_installed=0
      vol_installed=0
      env_installed=0

      rollback() {
        set +e
        if [ -e "$data_old" ]; then
          rm -rf "$data_live"
          mv "$data_old" "$data_live"
        elif [ "$data_installed" = 1 ]; then
          rm -rf "$data_live"
        fi
        if [ -e "$vol_old" ]; then
          rm -rf "$vol_live"
          mv "$vol_old" "$vol_live"
        elif [ "$vol_installed" = 1 ]; then
          rm -rf "$vol_live"
        fi
        if [ -e "$env_old" ]; then
          rm -f "$env_live"
          mv "$env_old" "$env_live"
        elif [ "$env_installed" = 1 ]; then
          rm -f "$env_live"
        fi
      }

      rm -rf "$data_old" "$vol_old"
      rm -f "$env_old"
      if [ -e "$data_live" ]; then
        if ! mv "$data_live" "$data_old"; then rollback; exit 1; fi
      fi
      if [ -e "$vol_live" ]; then
        if ! mv "$vol_live" "$vol_old"; then rollback; exit 1; fi
      fi
      if [ -e "$env_live" ]; then
        if ! mv "$env_live" "$env_old"; then rollback; exit 1; fi
      fi
      if ! mv "$data_stage" "$data_live"; then rollback; exit 1; fi
      data_installed=1
      if ! mv "$vol_stage" "$vol_live"; then rollback; exit 1; fi
      vol_installed=1
      if ! mv "$env_stage" "$env_live"; then rollback; exit 1; fi
      env_installed=1
      if ! chmod 0600 "$env_live"; then rollback; exit 1; fi
      rm -rf "$data_old" "$vol_old" /opt/onyx/.onyx-restore-data /var/lib/docker/.onyx-restore-volumes
      rm -f "$env_old"
    ' </dev/null \
      || die "failed to replace live state in $CONTAINER; previous state was restored where possible"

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

    log "checking restored state"
    env_sha="$(sha256sum "$BACKUP_DIR/opt_onyx.env" | awk '{print $1}')"
    actual_env_sha="$(lxc exec "$CONTAINER" -- sha256sum /opt/onyx/.env </dev/null \
      | tr -d '\r' | awk '{print $1}')"
    [ "$actual_env_sha" = "$env_sha" ] \
      || die "restored /opt/onyx/.env does not match the backup"
    lxc exec "$CONTAINER" -- test -d /opt/onyx/data </dev/null >/dev/null 2>&1 \
      || die "restored /opt/onyx/data is missing in $CONTAINER"

    expected="$(tr -d '\r' < "$BACKUP_DIR/volumes.txt" | sort)"
    actual="$(lxc exec "$CONTAINER" -- docker volume ls -q </dev/null | tr -d '\r' | sort)"
    if [ "$actual" != "$expected" ]; then
      echo "restored Docker volumes do not match the backup:" >&2
      diff -u <(printf '%s\n' "$expected") <(printf '%s\n' "$actual") >&2 || true
      exit 1
    fi

    trap - EXIT
    log "restored .env, /opt/onyx/data and $(wc -l < "$BACKUP_DIR/volumes.txt") Docker volume(s)"
    log "Docker is running and the compose stacks are stopped; start them with setup.sh."
    printf "    lxc exec %s -- bash -lc 'cd /opt/onyx && ./setup.sh --no-build --skip-auth'\n" "$CONTAINER"
    ;;
esac
