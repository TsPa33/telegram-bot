#!/usr/bin/env bash
# Rollback of the research adapter. The legacy adapter (8081) and the legacy MCP are never touched.
#   sudo bash rollback_research_adapter.sh            -> stop service, remove tailnet port 10000
#   sudo bash rollback_research_adapter.sh --previous -> restore the newest code backup and restart
#   sudo bash rollback_research_adapter.sh --purge    -> also drop carpot_research_ro and the env file
set -euo pipefail
DEST=/opt/carpot/oracle-research
case "${1:-}" in
  --previous)
    latest=$(ls -d "$DEST"/oracle_research.backup-* 2>/dev/null | sort | tail -1)
    [ -n "$latest" ] || { echo "no backup"; exit 2; }
    rm -rf "$DEST/oracle_research" && cp -a "$latest" "$DEST/oracle_research"
    systemctl restart carpot-oracle-research
    curl -fsS http://127.0.0.1:8082/health; exit 0 ;;
esac
tailscale serve --https=10000 off || true
systemctl disable --now carpot-oracle-research || true
if [ "${1:-}" = "--purge" ]; then
  mysql -e "DROP USER IF EXISTS 'carpot_research_ro'@'127.0.0.1'"
  rm -f /etc/carpot/oracle-research.env /etc/systemd/system/carpot-oracle-research.service
  systemctl daemon-reload
fi
tailscale serve status
echo "Research adapter rolled back; carpot-oracle-adapter untouched:"
systemctl is-active carpot-oracle-adapter
