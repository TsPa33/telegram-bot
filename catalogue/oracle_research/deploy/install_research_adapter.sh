#!/usr/bin/env bash
# REQUIRES OWNER APPROVAL. Installs the research adapter NEXT TO the existing adapter.
# Does not modify carpot-oracle-adapter (8081), its env file, carpot_catalogue_ro or tailscale serve on 443/8443/8444.
# Usage on the Oracle VM:  sudo bash install_research_adapter.sh /path/to/catalogue
set -euo pipefail
SRC=${1:?path to repository catalogue/ directory}
DEST=/opt/carpot/oracle-research
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

test -f /etc/carpot/oracle-research.env || { echo "Run create_research_db_user.sh first"; exit 2; }
if [ -d "$DEST/oracle_research" ]; then
  cp -a "$DEST/oracle_research" "$DEST/oracle_research.backup-$STAMP"   # rollback point
fi
install -d -m 0755 "$DEST"
rm -rf "$DEST/oracle_research.new"
cp -a "$SRC/oracle_research" "$DEST/oracle_research.new"
find "$DEST/oracle_research.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$DEST/oracle_research.new/studies/output" 2>/dev/null || true
[ -x "$DEST/.venv/bin/python" ] || /usr/bin/python3.12 -m venv "$DEST/.venv"
"$DEST/.venv/bin/pip" install --quiet --disable-pip-version-check -r "$DEST/oracle_research.new/requirements.txt"
rm -rf "$DEST/oracle_research"
mv "$DEST/oracle_research.new" "$DEST/oracle_research"
chown -R root:root "$DEST"
chmod -R go-w "$DEST"

install -m 0644 "$SRC/oracle_research/deploy/carpot-oracle-research.service" /etc/systemd/system/carpot-oracle-research.service
systemctl daemon-reload
systemctl enable --now carpot-oracle-research
systemctl restart carpot-oracle-research
sleep 2
curl -fsS http://127.0.0.1:8082/health
# Tailnet-only HTTPS on a NEW port; existing serve entries are left untouched.
tailscale serve --bg --https=10000 http://127.0.0.1:8082
tailscale serve status
echo "Installed. Backup (if any): $DEST/oracle_research.backup-$STAMP"
