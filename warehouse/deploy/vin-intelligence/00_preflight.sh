#!/usr/bin/env bash
# 00. Перевірка сервера ЛИШЕ НА ЧИТАННЯ. Нічого не встановлює і не змінює.
# Код виходу 0 — можна встановлювати; 1 — є блокер (причини виведено).
source "$(dirname "$0")/lib.sh"
trap - ERR
set +e            # звітний скрипт: перевіряє все й показує всі блокери, а не зупиняється на першому
fail=0
bad()  { printf 'БЛОКЕР: %s\n' "$*"; fail=1; }
ok()   { printf 'OK: %s\n' "$*"; }
note() { printf 'УВАГА: %s\n' "$*"; }

. /etc/os-release
[ "${ID:-}" = debian ] && [ "${VERSION_ID%%.*}" -ge 13 ] && ok "ОС: $PRETTY_NAME" || bad "потрібен Debian 13 (виявлено ${PRETTY_NAME:-?})"
ok "CPU: $(nproc) vCPU"
ram=$(avail_ram_gb); [ "$ram" -ge "$MIN_AVAIL_RAM_GB" ] && ok "доступна RAM ${ram} ГіБ" || bad "доступна RAM ${ram} ГіБ < ${MIN_AVAIL_RAM_GB}"
swapon --show --noheadings | grep -q . && ok "swap увімкнено" || note "swap відсутній: службу обмежено MemoryMax=1536M, PostgreSQL shared_buffers=512MB"
[ -d /srv ] || bad "/srv не існує"
srv=$(free_gb /srv); [ "$srv" -ge "$MIN_SRV_FREE_GB" ] && ok "/srv вільно ${srv} ГіБ" || bad "/srv вільно ${srv} ГіБ < ${MIN_SRV_FREE_GB}"
root_free=$(free_gb /); [ "$root_free" -ge 3 ] && ok "/ вільно ${root_free} ГіБ (пакети PostgreSQL ~0,2 ГіБ)" || bad "/ вільно ${root_free} ГіБ"
command -v python3 >/dev/null && ok "$(python3 --version)" || bad "python3 не знайдено"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || bad "потрібен Python ≥ 3.11"
for p in "$PGPORT" "$API_PORT"; do port_busy "$p" && bad "порт $p зайнятий" || ok "порт $p вільний"; done
if command -v pg_lsclusters >/dev/null; then
  pg_lsclusters
  pg_lsclusters -h | awk '{print $1"/"$2}' | grep -qx "$PGVER/$CLUSTER" && note "кластер $PGVER/$CLUSTER уже існує (повторне встановлення: дані збережуться)"
  pg_lsclusters -h | awk '$2=="main"' | grep -q . && note "є кластер main — VIN Intelligence його не чіпає"
else
  ok "PostgreSQL не встановлено: 10_install.sh встановить postgresql-$PGVER без кластера main"
fi
for s in carpot-data-studio-agent carpot-price-worker mysql nginx; do
  printf 'служба %-28s %s (не змінюється)\n' "$s" "$(systemctl show -p ActiveState --value "$s")"
done
ip -brief addr | awk '$1 ~ /^zt/ {print "ZeroTier інтерфейс: "$0}'
command -v tailscale >/dev/null && ok "Tailscale встановлено" || note "Tailscale не встановлено (див. README: мережа)"
[ -f "$PKG_ROOT/SHA256SUMS" ] && (cd "$PKG_ROOT" && sha256sum --quiet -c SHA256SUMS) && ok "контрольні суми пакета збігаються" || bad "контрольні суми пакета не збігаються або SHA256SUMS відсутній"
load=$(cut -d' ' -f1 /proc/loadavg); ok "навантаження load1=$load (імпорт краще запускати, коли парсер/Price Worker не зайняті)"
[ "$fail" = 0 ] && { echo "РЕЗУЛЬТАТ: блокерів немає"; exit 0; } || { echo "РЕЗУЛЬТАТ: є блокери — встановлення не починати"; exit 1; }
