#!/usr/bin/env bash
# Idempotent install of VIN Intelligence on Debian. DRY RUN by default: prints commands.
# Real run only after the owner's approval and a clean preflight:  APPLY=1 sudo -E ./install.sh
set -euo pipefail
APPLY=${APPLY:-0}; PGVER=${PGVER:-17}; CLUSTER=vinintel; PGPORT=${PGPORT:-5440}; APIPORT=${APIPORT:-8640}
ROOT=/srv/vin-intelligence; USER_NAME=vinintel
run(){ echo "+ $*"; [ "$APPLY" = 1 ] && eval "$@" || true; }
run "id $USER_NAME >/dev/null 2>&1 || useradd --system --home $ROOT --shell /usr/sbin/nologin $USER_NAME"
run "install -d -o $USER_NAME -g $USER_NAME -m 750 $ROOT $ROOT/app $ROOT/datasets $ROOT/logs $ROOT/backup"
# Dedicated cluster: never touches existing PostgreSQL clusters or Oracle/MySQL.
run "pg_lsclusters | grep -q ' $CLUSTER ' || pg_createcluster $PGVER $CLUSTER --port $PGPORT -- --auth-local=peer --auth-host=scram-sha-256"
run "sed -i \"s/^#\\?listen_addresses.*/listen_addresses = 'localhost'/\" /etc/postgresql/$PGVER/$CLUSTER/postgresql.conf"
run "pg_ctlcluster $PGVER $CLUSTER start"
run "sudo -u postgres psql -p $PGPORT -f $ROOT/app/warehouse/deploy/vin-intelligence/sql/roles.sql"
run "python3 -m venv $ROOT/venv && $ROOT/venv/bin/pip install -r $ROOT/app/warehouse/deploy/vin-intelligence/requirements.txt"
run "install -m 640 -o root -g $USER_NAME $ROOT/app/warehouse/deploy/vin-intelligence/vin-intelligence.env.example /etc/vin-intelligence.env"
run "install -m 644 $ROOT/app/warehouse/deploy/vin-intelligence/vin-intelligence.service /etc/systemd/system/"
run "systemctl daemon-reload && systemctl enable --now vin-intelligence"
echo "Next: import datasets (import_vpic.sh, import_astra.sh), set tokens in /etc/vin-intelligence.env, check /ready."
