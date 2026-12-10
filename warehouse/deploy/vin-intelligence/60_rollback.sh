#!/usr/bin/env bash
# 60. Відкат до попередніх наборів даних (runtime.env.prev + попередній ASTRA).
#   sudo ./60_rollback.sh            — повернути попередню версію наборів
#   sudo ./60_rollback.sh --disable  — зупинити та вимкнути службу (дані залишаються)
source "$(dirname "$0")/lib.sh"
require_root
if [ "${1:-}" = --disable ]; then
  systemctl disable --now vin-intelligence
  log "службу вимкнено; кластер і дані залишено. Повне видалення: 90_uninstall.sh"
  exit 0
fi
owner_q() { PGPASSFILE="$OWNER_PGPASS" psql -X -Atq -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$PGPORT" -U vin_owner -d vin_intelligence -c "$1"; }
prev_ds=""
if [ -f "$STATE/astra.prev" ]; then prev_ds=$(cat "$STATE/astra.prev"); fi   # файлу немає => активацій ще не було
if [ ! -f "$RUNTIME.prev" ] || [ -z "$prev_ds" ]; then
  log "попередньої активної версії немає — службу зупинено й вимкнено (дані залишено)"
  systemctl disable --now vin-intelligence
  exit 0
fi
owner_q "BEGIN; UPDATE astra.dataset SET active = (dataset = '$prev_ds'); COMMIT;" >/dev/null
cp -p "$RUNTIME.prev" "$RUNTIME"
systemctl restart vin-intelligence
bash "$PKG_DIR/50_healthcheck.sh"
log "відкат виконано: $(grep VPIC_DSN "$RUNTIME" | sed 's/.*\///') + $prev_ds"
