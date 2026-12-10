#!/usr/bin/env bash
# 30. Ідемпотентний імпорт ASTRA TAS + TARGA у новий набір (неактивний).
#   APPLY=1 sudo -E ./30_import_astra.sh astra-2026-12
source "$(dirname "$0")/lib.sh"
require_root
DS=${1:?вкажіть назву набору, напр. astra-2026-12}
[[ "$DS" =~ ^astra-[0-9]{4}-[0-9]{2}[a-z0-9-]*$ ]] || die "назва набору: astra-РРРР-ММ[...]"
require_apply "$@"
for f in data/TAS_Automobil.csv data/TG-Automobil.txt; do [ -f "$PKG_ROOT/$f" ] || die "немає $f"; sha_check "$f"; done
[ "$(free_gb /srv)" -ge 3 ] || die "/srv: для імпорту ASTRA потрібно ≥ 3 ГіБ"

exists=0
if [ "$APPLY" = 1 ]; then   # у пробному прогоні кластера ще може не бути
  exists=$(runuser -u postgres -- psql -X -Atq -p "$PGPORT" -c "SELECT 1 FROM pg_database WHERE datname='vin_intelligence'")
fi
if [ "$exists" != 1 ]; then
  run runuser -u postgres -- createdb -p "$PGPORT" -O vin_owner vin_intelligence
  run runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -p "$PGPORT" -d vin_intelligence \
      -c "REVOKE ALL ON DATABASE vin_intelligence FROM PUBLIC; GRANT CONNECT, TEMPORARY ON DATABASE vin_intelligence TO vin_ro;"
fi
if [ "$APPLY" = 1 ]; then
  owner_q() { PGPASSFILE="$OWNER_PGPASS" psql -X -Atq -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$PGPORT" -U vin_owner -d vin_intelligence -c "$1"; }
  if [ "$(owner_q "SELECT to_regclass('astra.dataset') IS NOT NULL")" = t ]; then   # перший імпорт: схеми ще немає
    active=$(owner_q "SELECT coalesce(string_agg(dataset, ','), '') FROM astra.dataset WHERE active")
    [ "$active" != "$DS" ] || die "$DS — активний набір; імпортуйте під новою назвою"
  fi
fi
run rm -f "$STATE/${DS}.verified"
log "імпорт ASTRA (~1–2 хв)…"
run env PGPASSFILE="$OWNER_PGPASS" PYTHONPATH="$ROOT/current" "$ROOT/venv/bin/python" -m app.services.vin_intelligence.astra_import \
    --dsn "postgresql://vin_owner@127.0.0.1:$PGPORT/vin_intelligence" \
    --tas "$PKG_ROOT/data/TAS_Automobil.csv" --targa "$PKG_ROOT/data/TG-Automobil.txt" --dataset "$DS" --no-activate
run env PGPASSFILE="$OWNER_PGPASS" psql -X -q -v ON_ERROR_STOP=1 -h 127.0.0.1 -p "$PGPORT" -U vin_owner -d vin_intelligence \
    -c "GRANT USAGE ON SCHEMA astra TO vin_ro; GRANT SELECT ON ALL TABLES IN SCHEMA astra TO vin_ro;"
[ "$APPLY" = 1 ] || exit 0

q() { PGPASSFILE="$SVC_PGPASS" psql -X -Atq -h 127.0.0.1 -p "$PGPORT" -U vin_ro -d vin_intelligence -c "$1"; }
configs=$(q "SELECT count(*) FROM astra.config WHERE dataset='$DS'")
masks=$(q "SELECT count(*) FROM astra.mask WHERE dataset='$DS' AND strong")
daf=$(q "SELECT count(DISTINCT mc.approval) FROM astra.mask m JOIN astra.mask_config mc USING (dataset, mask)
         WHERE m.dataset='$DS' AND m.wmi='XLR' AND 'XLRTE47MS0E774889' ~ m.pattern")
rejected=$(q "SELECT coalesce((manifest->'sources'->'TAS'->>'rejected_width')::int,0)+coalesce((manifest->'sources'->'TARGA'->>'rejected_width')::int,0) FROM astra.dataset WHERE dataset='$DS'")
[ "$configs" -ge 100000 ] || die "конфігурацій $configs (< 100 000)"
[ "$masks" -ge 20000 ] || die "сильних масок $masks (< 20 000)"
[ "$daf" -ge 10 ] || die "контроль DAF: $daf схвалень (< 10)"
[ "$rejected" = 0 ] || die "відхилено записів за шириною: $rejected"
printf 'dataset=%s\nconfigs=%s\nstrong_masks=%s\ndaf_control_approvals=%s\nverified_at=%s\n' "$DS" "$configs" "$masks" "$daf" "$(date -Is)" \
  > "$STATE/${DS}.verified"
log "ASTRA $DS перевірено: config=$configs, сильних масок=$masks, DAF=$daf схвалень, 0 відхилених. Не активовано."
