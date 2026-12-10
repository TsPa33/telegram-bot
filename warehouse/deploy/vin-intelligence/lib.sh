#!/usr/bin/env bash
# Common settings for the VIN Intelligence deployment scripts (sourced, not executed).
# Every command failure stops the script (set -Eeuo pipefail); nothing is masked.
set -Eeuo pipefail
umask 027

PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # <package>/scripts
PKG_ROOT="$(cd "$PKG_DIR/.." && pwd)"                    # <package>: scripts/ app/ wheels/ data/ SHA256SUMS
ROOT=/srv/vin-intelligence
PGDATA="$ROOT/pgdata"
PGVER=17
CLUSTER=vinintel
PGPORT=5440
API_PORT=8640
SVC_USER=vinintel
ETC=/etc/vin-intelligence
SECRETS="$ETC/secrets.env"          # passwords + API tokens: created once, never overwritten
RUNTIME="$ETC/runtime.env"          # active dataset DSNs (no secrets), switched atomically
OWNER_PGPASS="$ETC/owner.pgpass"    # root-only, used by imports
SVC_PGPASS="$ROOT/.pgpass"          # vinintel-only, used by the API (read-only role)
STATE="$ROOT/state"                 # verified dataset markers
MIN_SRV_FREE_GB=15
MIN_AVAIL_RAM_GB=3
APPLY=${APPLY:-0}

log()  { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die()  { printf 'ПОМИЛКА: %s\n' "$*" >&2; exit 1; }
trap 'die "команда завершилась з помилкою (рядок $LINENO): $BASH_COMMAND"' ERR

# run: prints the command; executes it only with APPLY=1. A failure stops the script.
run() {
  printf '+ %s\n' "$*"
  if [ "$APPLY" = 1 ]; then "$@"; fi
}

require_root()  { [ "$(id -u)" = 0 ] || die "запустіть через sudo"; }
require_apply() { [ "$APPLY" = 1 ] || { log "ПРОБНИЙ ПРОГІН (нічого не змінено). Для виконання: APPLY=1 sudo -E $0 $*"; }; }

pg_as_postgres() { runuser -u postgres -- psql -X -v ON_ERROR_STOP=1 -p "$PGPORT" "$@"; }

port_busy() { ss -Hltn "sport = :$1" | grep -q .; }

free_gb() { df -P -BG "$1" | awk 'NR==2 {gsub("G","",$4); print $4}'; }

avail_ram_gb() { awk '/MemAvailable/ {printf "%d", $2/1024/1024}' /proc/meminfo; }

sha_check() {   # sha_check <relative path in package> : must be listed in SHA256SUMS and match
  local rel=$1
  grep -q "  $rel\$" "$PKG_ROOT/SHA256SUMS" || die "$rel відсутній у SHA256SUMS"
  (cd "$PKG_ROOT" && grep "  $rel\$" SHA256SUMS | sha256sum --quiet -c -) || die "контрольна сума $rel не збігається"
  log "SHA256 OK: $rel"
}

read_secret() { # read_secret NAME -> value from $SECRETS (root only)
  local v
  v=$(awk -F= -v k="$1" '$1==k {sub(/^[^=]*=/,""); print}' "$SECRETS")
  [ -n "$v" ] || die "у $SECRETS немає $1"
  printf '%s' "$v"
}
