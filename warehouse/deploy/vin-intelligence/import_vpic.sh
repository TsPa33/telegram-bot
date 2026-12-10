#!/usr/bin/env bash
# Versioned vPIC import from the ORIGINAL custom backup (never copy a Windows pgdata).
# Usage: APPLY=1 ./import_vpic.sh /srv/vin-intelligence/datasets/vPICList_lite_2026_11.backup 2026_11
set -euo pipefail
APPLY=${APPLY:-0}; FILE=$1; VER=$2; PGPORT=${PGPORT:-5440}; DB=vpic_$VER
run(){ echo "+ $*"; [ "$APPLY" = 1 ] && eval "$@" || true; }
run "sha256sum '$FILE' | tee $FILE.sha256"
run "sudo -u postgres createdb -p $PGPORT -O vin_owner $DB"
run "sudo -u postgres pg_restore -p $PGPORT -d $DB --no-owner --no-privileges -j 4 '$FILE'"
run "sudo -u postgres psql -p $PGPORT -d $DB -c 'GRANT CONNECT, TEMPORARY ON DATABASE $DB TO vin_ro; GRANT USAGE ON SCHEMA vpic TO vin_ro; GRANT SELECT ON ALL TABLES IN SCHEMA vpic TO vin_ro; GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA vpic TO vin_ro;'"
run "sudo -u postgres psql -p $PGPORT -d $DB -Atc \"select count(*) from vpic.pattern\"   # expect 1685489 for 2026_11"
echo "Switch: set VIN_INTELLIGENCE_VPIC_DSN=.../$DB in /etc/vin-intelligence.env and restart. Rollback: point back to the previous vpic_<version>."
