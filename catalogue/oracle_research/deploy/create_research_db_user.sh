#!/usr/bin/env bash
# CarPot Oracle Research MCP 2.0 — dedicated least-privilege MySQL identity.
# REQUIRES OWNER APPROVAL. Run on the Oracle VM as administrator: sudo bash create_research_db_user.sh
# Idempotent. Does not touch carpot_catalogue_ro or any data.
#  - SELECT only, table by table, on td1q2018 base tables (no schema-wide or global grants);
#  - SELECT on four performance_schema summary tables (read-only diagnostics);
#  - no PROCESS, FILE, SUPER, RELOAD, LOCK TABLES, CREATE TEMPORARY TABLES, EXECUTE, GRANT OPTION;
#  - MAX_USER_CONNECTIONS 4 bounds parallel load;
#  - password generated here, passed to mysql via stdin, stored only in
#    /etc/carpot/oracle-research.env (0640 root:carpot-oracle-research), never printed.
set -euo pipefail
DB=td1q2018
DB_USER=carpot_research_ro
SERVICE_USER=carpot-oracle-research
ENV_FILE=/etc/carpot/oracle-research.env

id "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin "$SERVICE_USER"
[ -d /etc/carpot ] || install -d -m 0700 -o root -g root /etc/carpot   # never change an existing dir

exists=$(mysql -N -e "SELECT COUNT(*) FROM mysql.user WHERE user='$DB_USER' AND host='127.0.0.1'")
if [ "$exists" = "0" ]; then
  PW=$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-40)
  mysql <<SQL
CREATE USER '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$PW'
  WITH MAX_USER_CONNECTIONS 4 MAX_QUERIES_PER_HOUR 60000;
SQL
  umask 027
  KEY=$(openssl rand -hex 32)
  {
    echo "ORACLE_RESEARCH_MYSQL_HOST=127.0.0.1"
    echo "ORACLE_RESEARCH_MYSQL_PORT=3306"
    echo "ORACLE_RESEARCH_MYSQL_DATABASE=$DB"
    echo "ORACLE_RESEARCH_MYSQL_USER=$DB_USER"
    echo "ORACLE_RESEARCH_MYSQL_PASSWORD=$PW"
    echo "ORACLE_RESEARCH_KEY=$KEY"
    echo "ORACLE_RESEARCH_AUDIT_LOG=/var/lib/carpot-oracle-research/audit.jsonl"
    echo "ORACLE_RESEARCH_EXPORT_DIR=/var/lib/carpot-oracle-research/exports"
  } > "$ENV_FILE.tmp"
  chown root:"$SERVICE_USER" "$ENV_FILE.tmp"
  chmod 0640 "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  unset PW KEY
fi

tables=$(mysql -N -e "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='$DB' AND TABLE_TYPE='BASE TABLE'")
for t in $tables; do
  mysql -e "GRANT SELECT ON \`$DB\`.\`$t\` TO '$DB_USER'@'127.0.0.1'"
done
for t in events_statements_summary_by_digest table_io_waits_summary_by_index_usage \
         table_io_waits_summary_by_table global_status; do
  mysql -e "GRANT SELECT ON performance_schema.\`$t\` TO '$DB_USER'@'127.0.0.1'"
done
echo "Grants for $DB_USER (password never printed):"
mysql -N -e "SHOW GRANTS FOR '$DB_USER'@'127.0.0.1'" | grep -c "GRANT SELECT ON" | xargs echo "SELECT grants:"
mysql -N -e "SHOW GRANTS FOR '$DB_USER'@'127.0.0.1'" | grep -v "GRANT SELECT ON \`$DB\`" || true
