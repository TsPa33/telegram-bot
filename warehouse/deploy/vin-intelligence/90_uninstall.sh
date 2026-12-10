#!/usr/bin/env bash
# 90. ПОВНЕ видалення VIN Intelligence (служба, кластер vinintel, дані /srv/vin-intelligence, секрети).
#   CONFIRM=VIN-INTELLIGENCE APPLY=1 sudo -E ./90_uninstall.sh
# Пакети PostgreSQL не видаляються (можуть знадобитися іншим). Інші служби не чіпаються.
source "$(dirname "$0")/lib.sh"
require_root
[ "${CONFIRM:-}" = VIN-INTELLIGENCE ] || die "підтвердіть: CONFIRM=VIN-INTELLIGENCE"
require_apply "$@"
if [ -f /etc/systemd/system/vin-intelligence.service ]; then
  run systemctl disable --now vin-intelligence
  run rm -f /etc/systemd/system/vin-intelligence.service
  run systemctl daemon-reload
fi
if pg_lsclusters -h | awk '{print $1"/"$2}' | grep -qx "$PGVER/$CLUSTER"; then
  run pg_dropcluster --stop "$PGVER" "$CLUSTER"
fi
run rm -rf "$ROOT" "$ETC"
run rm -f /etc/postgresql-common/createcluster.d/50-vin-intelligence.conf
id "$SVC_USER" >/dev/null 2>&1 && run userdel "$SVC_USER"
log "VIN Intelligence видалено"
