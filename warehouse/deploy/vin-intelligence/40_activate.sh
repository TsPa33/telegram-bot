#!/usr/bin/env bash
# 40. Активація перевірених наборів і запуск служби. Невдала перевірка => автоматичний відкат.
#   APPLY=1 sudo -E ./40_activate.sh 2026_11 astra-2026-12
source "$(dirname "$0")/lib.sh"
require_root
VPIC=${1:?версія vPIC, напр. 2026_11}
DS=${2:?набір ASTRA, напр. astra-2026-12}
require_apply "$@"
[ -f "$STATE/vpic_${VPIC}.verified" ] || die "vPIC $VPIC не перевірено (20_import_vpic.sh)"
[ -f "$STATE/${DS}.verified" ] || die "ASTRA $DS не перевірено (30_import_astra.sh)"
[ -f "$ETC/api_tokens.env" ] && [ -f "$SVC_PGPASS" ] || die "немає секретів: спершу 10_install.sh"
[ "$APPLY" = 1 ] || { log "буде активовано vpic_$VPIC + $DS"; exit 0; }

owner_q() { PGPASSFILE="$OWNER_PGPASS" psql -X -Atq -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$PGPORT" -U vin_owner -d vin_intelligence -c "$1"; }
prev_ds=$(owner_q "SELECT coalesce(string_agg(dataset, ','), '') FROM astra.dataset WHERE active")
bind=127.0.0.1
if [ -f "$RUNTIME" ]; then
  cp -p "$RUNTIME" "$RUNTIME.prev"
  bind=$(awk -F= '$1=="VIN_INTELLIGENCE_BIND" {print $2}' "$RUNTIME"); bind=${bind:-127.0.0.1}
fi
printf '%s\n' "$prev_ds" > "$STATE/astra.prev"

tmp=$(mktemp "$ETC/.runtime.XXXXXX")
cat > "$tmp" <<ENV
# Активні набори даних VIN Intelligence (без секретів). Змінюється лише 40_activate.sh / 60_rollback.sh.
VIN_INTELLIGENCE_VPIC_DSN=postgresql://vin_ro@127.0.0.1:$PGPORT/vpic_$VPIC
VIN_INTELLIGENCE_ASTRA_DSN=postgresql://vin_ro@127.0.0.1:$PGPORT/vin_intelligence
VIN_INTELLIGENCE_BIND=$bind
VIN_INTELLIGENCE_PORT=$API_PORT
VIN_INTELLIGENCE_TIMEOUT=3
VIN_INTELLIGENCE_MAX_CONCURRENCY=16
PGPASSFILE=$SVC_PGPASS
ENV
chmod 644 "$tmp"
owner_q "BEGIN; UPDATE astra.dataset SET active = (dataset = '$DS'); COMMIT;" >/dev/null
[ "$(owner_q "SELECT count(*) FROM astra.dataset WHERE active AND dataset='$DS'")" = 1 ] || die "набір $DS не активовано"
mv "$tmp" "$RUNTIME"
log "активовано vpic_$VPIC + $DS (попередній ASTRA: ${prev_ds:-немає})"

systemctl enable vin-intelligence
systemctl restart vin-intelligence
if ! bash "$PKG_DIR/50_healthcheck.sh"; then
  log "перевірка не пройшла — автоматичний відкат"
  bash "$PKG_DIR/60_rollback.sh"
  exit 1
fi
log "VIN Intelligence працює. Токен для Warehouse: $ETC/api_tokens.env (VIN_INTELLIGENCE_TOKENS)."
