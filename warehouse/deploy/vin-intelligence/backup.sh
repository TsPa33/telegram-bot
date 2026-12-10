#!/usr/bin/env bash
# Datasets are re-importable from their checksummed originals; back up the manifests and the
# shared registry is in the Warehouse DB (covered by Warehouse backups). Dumps stay private.
set -euo pipefail
PGPORT=${PGPORT:-5440}; OUT=/srv/vin-intelligence/backup/$(date +%Y%m%d)
install -d -m 750 "$OUT"
sudo -u postgres pg_dump -p $PGPORT -d vin_intelligence -n astra -t astra.dataset -Fc -f "$OUT/astra_manifest.dump"
cp /srv/vin-intelligence/datasets/*.sha256 "$OUT/" 2>/dev/null || true
find /srv/vin-intelligence/backup -maxdepth 1 -type d -mtime +30 -exec rm -rf {} +
