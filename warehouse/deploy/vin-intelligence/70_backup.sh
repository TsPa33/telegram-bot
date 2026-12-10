#!/usr/bin/env bash
# 70. Резервна копія метаданих (набори даних відтворюються з оригіналів у пакеті).
#   sudo ./70_backup.sh
# Зберігає: маніфести наборів ASTRA, маркери перевірок, runtime.env (без секретів). 30 днів.
source "$(dirname "$0")/lib.sh"
require_root
out="$ROOT/backup/$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$out"
runuser -u postgres -- pg_dump -p "$PGPORT" -d vin_intelligence -t astra.dataset -Fc > "$out/astra_dataset_manifest.dump"
cp -p "$STATE"/*.verified "$out/"
[ ! -f "$RUNTIME" ] || cp -p "$RUNTIME" "$out/"
find "$ROOT/backup" -mindepth 1 -maxdepth 1 -type d -mtime +30 -exec rm -rf {} +
log "резервна копія: $out (секрети не копіюються: $ETC зберігайте окремо)"
