#!/usr/bin/env bash
# 10. Встановлення VIN Intelligence (ідемпотентне). Без APPLY=1 — лише показує команди.
#   APPLY=1 sudo -E ./10_install.sh
# Не чіпає MySQL, nginx, ZeroTier, carpot-data-studio-agent, carpot-price-worker.
# Службу НЕ запускає: її вмикає 40_activate.sh після перевірених імпортів.
source "$(dirname "$0")/lib.sh"
require_root
require_apply "$@"
RELEASE=$(cat "$PKG_ROOT/VERSION")

# --- 0. Ресурси й порти (порти можуть бути зайняті лише нашим кластером/службою) ---------------
[ "$(free_gb /srv)" -ge "$MIN_SRV_FREE_GB" ] || die "/srv: менше ${MIN_SRV_FREE_GB} ГіБ"
[ "$(avail_ram_gb)" -ge "$MIN_AVAIL_RAM_GB" ] || die "доступна RAM менше ${MIN_AVAIL_RAM_GB} ГіБ"
ours_pg=0
if command -v pg_lsclusters >/dev/null && pg_lsclusters -h | awk '{print $1"/"$2}' | grep -qx "$PGVER/$CLUSTER"; then ours_pg=1; fi
if port_busy "$PGPORT" && [ "$ours_pg" = 0 ]; then die "порт $PGPORT зайнятий іншою програмою"; fi
if port_busy "$API_PORT" && [ "$(systemctl show -p ActiveState --value vin-intelligence)" != active ]; then
  die "порт $API_PORT зайнятий іншою програмою"
fi
(cd "$PKG_ROOT" && sha256sum --quiet -c SHA256SUMS) || die "пакет пошкоджено: SHA256SUMS не збігається"
log "перевірки пройдено, реліз $RELEASE"

# --- 1. Системні пакети (без автоматичного кластера main) -----------------------------------
if ! dpkg -s "postgresql-$PGVER" >/dev/null 2>&1; then
  run install -d -m 755 /etc/postgresql-common/createcluster.d
  if [ "$APPLY" = 1 ]; then
    printf '# VIN Intelligence: do not create the default "main" cluster on install\ncreate_main_cluster = false\n' \
      > /etc/postgresql-common/createcluster.d/50-vin-intelligence.conf
  fi
  run apt-get update
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      "postgresql-$PGVER" "postgresql-client-$PGVER" python3-venv ca-certificates curl
else
  log "postgresql-$PGVER уже встановлено"
  dpkg -s python3-venv >/dev/null 2>&1 || run env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-venv
fi

# --- 2. Користувач і каталоги ------------------------------------------------------------------
id "$SVC_USER" >/dev/null 2>&1 || run useradd --system --home-dir "$ROOT" --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
run install -d -o root -g "$SVC_USER" -m 750 "$ROOT" "$ROOT/releases" "$ROOT/datasets" "$STATE"
run install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$ROOT/logs"
run install -d -o root -g root -m 700 "$ETC" "$ROOT/backup"

# --- 3. Код (релізи поруч, current — посилання) -------------------------------------------------
if [ ! -d "$ROOT/releases/$RELEASE" ]; then
  run cp -a "$PKG_ROOT/app" "$ROOT/releases/$RELEASE"
  run chown -R root:"$SVC_USER" "$ROOT/releases/$RELEASE"
  run chmod -R g+rX,o-rwx "$ROOT/releases/$RELEASE"
fi
run ln -sfn "$ROOT/releases/$RELEASE" "$ROOT/current"

# --- 4. Python venv із локальних wheel (офлайн, CPython 3.13 manylinux) ------------------------
[ -x "$ROOT/venv/bin/python" ] || run python3 -m venv "$ROOT/venv"
run "$ROOT/venv/bin/pip" install --no-index --find-links "$PKG_ROOT/wheels" -r "$PKG_ROOT/scripts/requirements.txt"
run "$ROOT/venv/bin/python" -c "import fastapi, uvicorn, psycopg, pydantic, httpx; print('python deps OK')"

# --- 5. Окремий кластер PostgreSQL із даними на /srv ----------------------------------------------
if [ "$ours_pg" = 0 ]; then
  run install -d -o postgres -g postgres -m 700 "$PGDATA"
  run pg_createcluster "$PGVER" "$CLUSTER" --port "$PGPORT" --datadir "$PGDATA" --start-conf auto \
      -- --auth-local=peer --auth-host=scram-sha-256 --data-checksums
fi
if [ "$APPLY" = 1 ]; then
  cat > "/etc/postgresql/$PGVER/$CLUSTER/conf.d/10-vin-intelligence.conf" <<CONF
# VIN Intelligence: localhost only, SCRAM, bounded memory (no swap on this host)
listen_addresses = 'localhost'
port = $PGPORT
password_encryption = 'scram-sha-256'
max_connections = 40
shared_buffers = 512MB
work_mem = 16MB
maintenance_work_mem = 256MB
effective_cache_size = 2GB
CONF
fi
run systemctl enable --now "postgresql@$PGVER-$CLUSTER"
if [ "$APPLY" = 1 ]; then
  systemctl restart "postgresql@$PGVER-$CLUSTER"
  datadir=$(runuser -u postgres -- psql -X -Atq -p "$PGPORT" -c 'SHOW data_directory')
  [ "$datadir" = "$PGDATA" ] || die "data_directory=$datadir, очікувалось $PGDATA"
  [ "$(runuser -u postgres -- psql -X -Atq -p "$PGPORT" -c 'SHOW listen_addresses')" = localhost ] || die "PostgreSQL слухає не лише localhost"
  grep -Eq '^host\s+all\s+all\s+127\.0\.0\.1/32\s+scram-sha-256' "/etc/postgresql/$PGVER/$CLUSTER/pg_hba.conf" \
    || die "pg_hba.conf: немає SCRAM для 127.0.0.1"
  log "PostgreSQL: $datadir, localhost, SCRAM"
fi

# --- 6. Секрети: створюються ОДИН раз, ніколи не перезаписуються ------------------------------
gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
if [ "$APPLY" = 1 ]; then
  if [ ! -f "$SECRETS" ]; then
    tmp=$(mktemp "$ETC/.secrets.XXXXXX")
    printf 'VIN_OWNER_PASSWORD=%s\nVIN_RO_PASSWORD=%s\n' "$(gen)" "$(gen)" > "$tmp"
    chmod 600 "$tmp"; mv -n "$tmp" "$SECRETS"
    log "створено $SECRETS"
  else
    log "$SECRETS існує — не змінюється"
  fi
  if [ ! -f "$ETC/api_tokens.env" ]; then
    tmp=$(mktemp "$ETC/.tokens.XXXXXX")
    printf 'VIN_INTELLIGENCE_TOKENS=%s\n' "$(gen)" > "$tmp"
    chmod 600 "$tmp"; mv -n "$tmp" "$ETC/api_tokens.env"
    log "створено $ETC/api_tokens.env (токен для Warehouse: VIN_INTELLIGENCE_TOKEN)"
  else
    log "$ETC/api_tokens.env існує — не змінюється"
  fi
  OWNER_PW=$(read_secret VIN_OWNER_PASSWORD); RO_PW=$(read_secret VIN_RO_PASSWORD)
  # Паролі передаються через stdin, не через аргументи (не видно в ps).
  runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -p "$PGPORT" <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vin_owner') THEN CREATE ROLE vin_owner LOGIN; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vin_ro') THEN CREATE ROLE vin_ro LOGIN; END IF;
END \$\$;
ALTER ROLE vin_owner WITH LOGIN PASSWORD '$OWNER_PW';
ALTER ROLE vin_ro WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '$RO_PW';
ALTER ROLE vin_ro SET statement_timeout = '5s';
ALTER ROLE vin_ro SET idle_in_transaction_session_timeout = '10s';
SQL
  umask 077
  printf '127.0.0.1:%s:*:vin_owner:%s\n' "$PGPORT" "$OWNER_PW" > "$OWNER_PGPASS"; chmod 600 "$OWNER_PGPASS"
  printf '127.0.0.1:%s:*:vin_ro:%s\n' "$PGPORT" "$RO_PW" > "$SVC_PGPASS"
  chown "$SVC_USER":"$SVC_USER" "$SVC_PGPASS"; chmod 600 "$SVC_PGPASS"
  umask 027
  # SCRAM is really required: a wrong password must be refused.
  if PGPASSWORD=wrong-password psql -X -h 127.0.0.1 -p "$PGPORT" -U vin_ro -d postgres -Atqc 'select 1' >/dev/null 2>&1; then
    die "SCRAM не працює: хибний пароль прийнято"
  fi
  PGPASSFILE="$OWNER_PGPASS" psql -X -h 127.0.0.1 -p "$PGPORT" -U vin_owner -d postgres -Atqc 'select 1' >/dev/null \
    || die "vin_owner не може увійти через SCRAM"
  log "SCRAM: хибний пароль відхилено, vin_owner увійшов"
fi

# --- 7. systemd-юніт (не вмикається тут) ---------------------------------------------------------
run install -m 644 "$PKG_ROOT/scripts/vin-intelligence.service" /etc/systemd/system/vin-intelligence.service
run systemctl daemon-reload
log "Готово. Далі: 20_import_vpic.sh, 30_import_astra.sh, 40_activate.sh (служба ще не запущена)."
