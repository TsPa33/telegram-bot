#!/usr/bin/env bash
# 20. Імпорт NHTSA vPIC з ОРИГІНАЛЬНОГО backup у нову версійну БД vpic_<версія>.
#   APPLY=1 sudo -E ./20_import_vpic.sh 2026_11
# Активну версію не змінює (це робить 40_activate.sh). pg_restore зупиняється на першій помилці.
source "$(dirname "$0")/lib.sh"
require_root
VER=${1:?вкажіть версію, напр. 2026_11}
[[ "$VER" =~ ^[0-9]{4}_[0-9]{2}$ ]] || die "версія має вигляд РРРР_ММ"
FILE_REL="data/vPICList_lite_${VER}.backup"
DB="vpic_${VER}"
require_apply "$@"
[ -f "$PKG_ROOT/$FILE_REL" ] || die "немає $FILE_REL"
sha_check "$FILE_REL"
[ "$(free_gb /srv)" -ge 5 ] || die "/srv: для імпорту vPIC потрібно ≥ 5 ГіБ"
if [ -f "$RUNTIME" ] && grep -q "/$DB\$" "$RUNTIME"; then die "$DB — активна версія; імпортуйте нову версію або виконайте відкат"; fi

exists=0
if [ "$APPLY" = 1 ]; then   # у пробному прогоні кластера ще може не бути
  exists=$(runuser -u postgres -- psql -X -Atq -p "$PGPORT" -c "SELECT 1 FROM pg_database WHERE datname='$DB'")
fi
if [ "$exists" = 1 ]; then
  [ "${FORCE:-0}" = 1 ] || die "$DB уже існує (неактивна). Повторний імпорт: FORCE=1"
  run runuser -u postgres -- dropdb -p "$PGPORT" "$DB"
fi
run rm -f "$STATE/vpic_${VER}.verified"
run install -o root -g postgres -m 640 "$PKG_ROOT/$FILE_REL" "$ROOT/datasets/vPICList_lite_${VER}.backup"
run runuser -u postgres -- createdb -p "$PGPORT" -O vin_owner "$DB"
log "pg_restore (кілька хвилин)…"
run runuser -u postgres -- pg_restore -p "$PGPORT" -d "$DB" --no-owner --no-privileges --exit-on-error -j 4 \
    "$ROOT/datasets/vPICList_lite_${VER}.backup"
run runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -p "$PGPORT" -d "$DB" -c "
  REVOKE ALL ON DATABASE $DB FROM PUBLIC;
  GRANT CONNECT, TEMPORARY ON DATABASE $DB TO vin_ro;
  GRANT USAGE ON SCHEMA vpic TO vin_ro;
  GRANT SELECT ON ALL TABLES IN SCHEMA vpic TO vin_ro;
  GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA vpic TO vin_ro;
  ANALYZE;"
[ "$APPLY" = 1 ] || exit 0

# --- Сувора перевірка під runtime-роллю vin_ro (SCRAM) ---------------------------------------
q() { PGPASSFILE="$SVC_PGPASS" psql -X -Atq -h 127.0.0.1 -p "$PGPORT" -U vin_ro -d "$DB" -c "$1"; }
patterns=$(q "SELECT count(*) FROM vpic.pattern")
wmi=$(q "SELECT count(*) FROM vpic.wmi")
[ "$patterns" -ge 1000000 ] || die "vpic.pattern = $patterns (< 1 000 000)"
[ "$wmi" -ge 10000 ] || die "vpic.wmi = $wmi (< 10 000)"
make=$(q "SELECT value FROM vpic.spVinDecode('YV4A22PK2G1092943') WHERE variable='Make'")
model=$(q "SELECT value FROM vpic.spVinDecode('YV4A22PK2G1092943') WHERE variable='Model'")
[ "$make" = VOLVO ] && [ "$model" = XC90 ] || die "контрольне декодування дало '$make $model' замість 'VOLVO XC90'"
write=$(q "SELECT has_table_privilege('vin_ro','vpic.pattern','INSERT')")
[ "$write" = f ] || die "vin_ro має право запису"
printf 'version=%s\nsha256=%s\npatterns=%s\nwmi=%s\nverified_at=%s\n' "$VER" \
  "$(sha256sum "$ROOT/datasets/vPICList_lite_${VER}.backup" | awk '{print $1}')" "$patterns" "$wmi" "$(date -Is)" \
  > "$STATE/vpic_${VER}.verified"
log "vPIC $VER перевірено: pattern=$patterns, wmi=$wmi, контроль VOLVO XC90. Не активовано."
