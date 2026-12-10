#!/usr/bin/env bash
# Idempotent ASTRA TAS/TARGA import into a dataset version (previous versions stay for rollback).
# Usage: APPLY=1 ./import_astra.sh TAS_Automobil.csv TG-Automobil.txt astra-2026-12
set -euo pipefail
APPLY=${APPLY:-0}; TAS=$1; TARGA=$2; DS=$3; ROOT=/srv/vin-intelligence; PGPORT=${PGPORT:-5440}
run(){ echo "+ $*"; [ "$APPLY" = 1 ] && eval "$@" || true; }
run "sha256sum '$TAS' '$TARGA' | tee $ROOT/datasets/$DS.sha256"
run "sudo -u postgres psql -p $PGPORT -Atc \"select 1 from pg_database where datname='vin_intelligence'\" | grep -q 1 || sudo -u postgres createdb -p $PGPORT -O vin_owner vin_intelligence"
run "cd $ROOT/app/warehouse/backend && sudo -u vinintel $ROOT/venv/bin/python -m app.services.vin_intelligence.astra_import --dsn 'postgresql://vin_owner@localhost:$PGPORT/vin_intelligence' --tas '$TAS' --targa '$TARGA' --dataset $DS"
run "sudo -u postgres psql -p $PGPORT -d vin_intelligence -c 'GRANT CONNECT, TEMPORARY ON DATABASE vin_intelligence TO vin_ro; GRANT USAGE ON SCHEMA astra TO vin_ro; GRANT SELECT ON ALL TABLES IN SCHEMA astra TO vin_ro;'"
echo "Rollback: UPDATE astra.dataset SET active = (dataset = '<previous>'); then restart the service."
