#!/usr/bin/env bash
# READ-ONLY preflight of the Debian host for VIN Intelligence (issue #634 §16).
# Changes nothing: no install, no restart, no writes outside stdout.
set -u
section(){ printf '\n== %s\n' "$1"; }
section "OS";        cat /etc/os-release 2>/dev/null | grep -E '^(PRETTY_NAME|VERSION_ID)='; uname -r
section "CPU";       nproc; grep -m1 'model name' /proc/cpuinfo
section "Memory";    free -h
section "Disk";      df -h / /srv /var/lib/postgresql 2>/dev/null | sort -u
section "Load";      uptime; ps -eo pid,comm,%cpu,%mem --sort=-%cpu | head -12
section "PostgreSQL clusters"; (command -v pg_lsclusters >/dev/null && pg_lsclusters) || echo "pg_lsclusters not found"
section "MySQL/Oracle"; systemctl is-active mysql mariadb 2>/dev/null; ls -d /var/lib/mysql 2>/dev/null
section "Containers"; (command -v docker >/dev/null && docker ps --format '{{.Names}} {{.Image}} {{.Status}}') || echo "docker not found"
section "Services";  systemctl list-units --type=service --state=running --no-pager | grep -iE 'carpot|price|aleto|agent|postgres|mysql|tailscale|caddy|nginx' || true
section "Listening ports"; ss -ltnp 2>/dev/null | awk 'NR==1||/LISTEN/' | head -40
section "Port candidates for VIN Intelligence (must be free)"; for p in 5440 8640; do ss -ltn "sport = :$p" | grep -q LISTEN && echo "$p BUSY" || echo "$p free"; done
section "Tailscale";  (command -v tailscale >/dev/null && tailscale status --self --peers=false) || echo "tailscale not found"
section "Backups";    ls -la /srv/carpot/archive /backup 2>/dev/null | head; systemctl list-timers --no-pager 2>/dev/null | grep -iE 'backup|carpot' || true
section "Python";     python3 --version; ls /usr/lib/postgresql 2>/dev/null
echo; echo "Decision rule: stop if free RAM < 3 GB, free disk < 15 GB, port busy, or a parser/Price Worker job is running heavy."
