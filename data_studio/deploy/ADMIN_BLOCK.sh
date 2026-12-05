#!/bin/bash
# CarPot Data Studio 1.0: ЄДИНИЙ блок адміністратора. Вставити в консоль root на d13-srv (наприклад: sudo -i, потім вставити).
# Що робить і чому:
#  1. Перевіряє, що /srv змонтовано й користувач carpot-deploy існує.
#  2. Створює лише /srv/carpot/{data,cache,exports,logs,archive} і /srv/carpot-backup (власник carpot-deploy, 750).
#     Права й власника /srv, /srv/mysql, /srv/www, /srv/backups не змінює.
#  3. Записує юніти systemd і правило logrotate з тексту цього блоку (не з каталогів carpot-deploy) і звіряє SHA-256.
#     Усі служби працюють від carpot-deploy; root не запускає код чи конфігурацію, які carpot-deploy може змінити.
#  4. Записує /etc/sudoers.d/carpot-data-studio: carpot-deploy може лише start/stop своїх служб; перевірка visudo.
#  5. Вмикає агент CRM, Price Worker і щоденну копію бази. Нічого не запускає зараз: служби стартують,
#     коли з'являться токени (скрипт власника) і дані на /srv. Масовий парсинг (carpot-aleto-queue) НЕ вмикається.
# MySQL, Webmin, SSH, ZeroTier, мережу та брандмауер не змінює. Відкат: див. кінець блоку.
set -euo pipefail
umask 022
findmnt -no TARGET /srv | grep -qx /srv || { echo "/srv не змонтовано"; exit 1; }
id carpot-deploy >/dev/null
for d in /srv/carpot /srv/carpot/data /srv/carpot/cache /srv/carpot/exports /srv/carpot/logs /srv/carpot/archive /srv/carpot-backup; do
  install -d -o carpot-deploy -g carpot-deploy -m 750 "$d"
done
cat > /etc/systemd/system/carpot-aleto-queue.service <<'CARPOT_EOF'
[Unit]
Description=CarPot Data Studio: Aleto queue (Catalogue Studio parser, headless)
Documentation=file:///opt/carpot/CHECKPOINT.md
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/srv

[Service]
Type=simple
User=carpot-deploy
Group=carpot-deploy
WorkingDirectory=/opt/carpot
Environment=PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
# Below 15 GB or 10 % free on /srv the queue does not start.
ExecStartPre=/opt/carpot/venv/bin/python /opt/carpot/app/current/data_studio/maintenance.py check-disk --path /srv
ExecStart=/opt/carpot/venv/bin/python /opt/carpot/app/current/data_studio/aleto_worker.py \
  --studio /opt/carpot/app/current/tools/local-aleto \
  --db /srv/carpot/data/aleto/local_aleto.sqlite3 \
  --state /opt/carpot/run/aleto-queue.json run
# SIGTERM pauses after the current request (one request at most, 3 s apart).
KillSignal=SIGTERM
TimeoutStopSec=120
# 3 = the source refused access (401/403/429/CAPTCHA): stays stopped until an administrator resumes the queue.
Restart=on-failure
RestartSec=10min
RestartPreventExitStatus=3
Nice=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/srv/carpot/data /srv/carpot/logs /opt/carpot/run
MemoryMax=4G
CPUQuota=200%
# Not enabled: mass parsing starts only by the owner's decision (CRM Data Studio, «Запустити»).
CARPOT_EOF
chown root:root /etc/systemd/system/carpot-aleto-queue.service; chmod 644 /etc/systemd/system/carpot-aleto-queue.service
echo '310d2225669b13b2be066ef17b694209a8e62b72687ebb9d18aa4582965fbcf1  /etc/systemd/system/carpot-aleto-queue.service' | sha256sum -c --quiet
cat > /etc/systemd/system/carpot-price-worker.service <<'CARPOT_EOF'
[Unit]
Description=CarPot Data Studio: Price Worker (Price Engine 1.0)
Documentation=file:///opt/carpot/CHECKPOINT.md
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/srv
ConditionPathExists=/opt/carpot/etc/price-worker.env
ConditionPathExists=/srv/carpot/data/aleto/local_aleto.sqlite3

[Service]
Type=simple
User=carpot-deploy
Group=carpot-deploy
WorkingDirectory=/opt/carpot/app/current
Environment=PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/carpot/app/current:/opt/carpot/app/current/warehouse/backend
# PRICE_WORKER_TOKEN and PRICE_SIGNING_KEY of the queue server; the file is 0600 and never printed.
EnvironmentFile=/opt/carpot/etc/price-worker.env
ExecStart=/opt/carpot/venv/bin/python -m price_engine.worker --config /opt/carpot/etc/price-worker.json
Restart=always
RestartSec=30
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/srv/carpot/cache/price-worker
MemoryMax=2G

[Install]
WantedBy=multi-user.target
CARPOT_EOF
chown root:root /etc/systemd/system/carpot-price-worker.service; chmod 644 /etc/systemd/system/carpot-price-worker.service
echo 'a168c1fce9c768fffbcf85942b36097e20360b9a6996fac4074b46f20f830338  /etc/systemd/system/carpot-price-worker.service' | sha256sum -c --quiet
cat > /etc/systemd/system/carpot-data-studio-agent.service <<'CARPOT_EOF'
[Unit]
Description=CarPot Data Studio: CRM agent (outbound HTTPS to the Data Studio hub)
Documentation=file:///opt/carpot/CHECKPOINT.md
After=network-online.target
Wants=network-online.target
RequiresMountsFor=/srv
ConditionPathExists=/opt/carpot/etc/data-studio-agent.env
ConditionPathExists=/srv/carpot/data/aleto/local_aleto.sqlite3

[Service]
Type=simple
User=carpot-deploy
Group=carpot-deploy
WorkingDirectory=/opt/carpot/app/current
Environment=PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
EnvironmentFile=/opt/carpot/etc/data-studio-agent.env
ExecStart=/opt/carpot/venv/bin/python /opt/carpot/app/current/data_studio/agent.py --config /opt/carpot/etc/data-studio-agent.json
Restart=always
RestartSec=30
# The agent starts and stops the queue only through the owner's rule in /etc/sudoers.d/carpot-data-studio,
# so privileges may not be dropped for good here (sudo). /usr, /boot and /etc stay read-only.
ProtectSystem=full
ProtectHome=yes
PrivateTmp=yes
MemoryMax=1G

[Install]
WantedBy=multi-user.target
CARPOT_EOF
chown root:root /etc/systemd/system/carpot-data-studio-agent.service; chmod 644 /etc/systemd/system/carpot-data-studio-agent.service
echo '6c799324798cedd100d04dadf8486655e39c20d14bbfe3889b81d9e2da37a78f  /etc/systemd/system/carpot-data-studio-agent.service' | sha256sum -c --quiet
cat > /etc/systemd/system/carpot-aleto-backup.service <<'CARPOT_EOF'
[Unit]
Description=CarPot Data Studio: consistent copy of the Aleto database
RequiresMountsFor=/srv

[Service]
Type=oneshot
User=carpot-deploy
Group=carpot-deploy
Environment=PYTHONUTF8=1
ExecStart=/opt/carpot/venv/bin/python /opt/carpot/app/current/data_studio/backup_db.py \
  /srv/carpot/data/aleto/local_aleto.sqlite3 /srv/carpot-backup --keep 14
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/srv/carpot-backup
CARPOT_EOF
chown root:root /etc/systemd/system/carpot-aleto-backup.service; chmod 644 /etc/systemd/system/carpot-aleto-backup.service
echo 'b3d849a63b9ebb35b485d7a111d8767f16b7fc8e0c5546b933adeb3e872d567d  /etc/systemd/system/carpot-aleto-backup.service' | sha256sum -c --quiet
cat > /etc/systemd/system/carpot-aleto-backup.timer <<'CARPOT_EOF'
[Unit]
Description=Daily copy of the CarPot Aleto database

[Timer]
OnCalendar=*-*-* 04:20
RandomizedDelaySec=10min
Persistent=true

[Install]
WantedBy=timers.target
CARPOT_EOF
chown root:root /etc/systemd/system/carpot-aleto-backup.timer; chmod 644 /etc/systemd/system/carpot-aleto-backup.timer
echo '13df0965760885c1d7e790f9261ff271994de25dadb7ab3f67023ec9258ffad2  /etc/systemd/system/carpot-aleto-backup.timer' | sha256sum -c --quiet
cat > /etc/logrotate.d/carpot-data-studio <<'CARPOT_EOF'
/srv/carpot/logs/*.log /srv/carpot/logs/*/*.log {
    su carpot-deploy carpot-deploy
    weekly
    rotate 12
    maxsize 100M
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
}
CARPOT_EOF
chown root:root /etc/logrotate.d/carpot-data-studio; chmod 644 /etc/logrotate.d/carpot-data-studio
echo 'c5deee2fef582290c5738a9a71df15cf1bc53d4f5b6aa1b24c949e4e51bc5a63  /etc/logrotate.d/carpot-data-studio' | sha256sum -c --quiet
cat > /root/carpot-data-studio.sudoers.new <<'CARPOT_EOF'
# CarPot Data Studio: carpot-deploy may start and stop only its own services. No other root command.
carpot-deploy ALL=(root) NOPASSWD: /usr/bin/systemctl start carpot-aleto-queue.service, /usr/bin/systemctl stop carpot-aleto-queue.service, /usr/bin/systemctl start carpot-price-worker.service, /usr/bin/systemctl stop carpot-price-worker.service, /usr/bin/systemctl restart carpot-price-worker.service, /usr/bin/systemctl start carpot-data-studio-agent.service, /usr/bin/systemctl restart carpot-data-studio-agent.service, /usr/bin/systemctl start carpot-aleto-backup.service
CARPOT_EOF
echo '5f0c6b00a4a063458b4070765b4aff1212325cdc83fefac98e5dcd3c366b3116  /root/carpot-data-studio.sudoers.new' | sha256sum -c --quiet
visudo -cf /root/carpot-data-studio.sudoers.new
install -o root -g root -m 440 /root/carpot-data-studio.sudoers.new /etc/sudoers.d/carpot-data-studio
rm -f /root/carpot-data-studio.sudoers.new
visudo -c >/dev/null
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/carpot-*.service /etc/systemd/system/carpot-*.timer || true
logrotate -d /etc/logrotate.d/carpot-data-studio >/dev/null 2>&1 || echo "logrotate: перевірте /etc/logrotate.d/carpot-data-studio (служби це не зупиняє)"
systemctl enable carpot-data-studio-agent.service carpot-price-worker.service
systemctl enable --now carpot-aleto-backup.timer
systemctl list-unit-files 'carpot-*' --no-pager
ls -ld /srv /srv/carpot /srv/carpot/* /srv/carpot-backup
sudo -l -U carpot-deploy | tail -3
echo CARPOT_ADMIN_DONE
# Відкат (лише за потреби):
#   systemctl disable --now carpot-data-studio-agent.service carpot-price-worker.service carpot-aleto-backup.timer carpot-aleto-queue.service
#   rm /etc/systemd/system/carpot-*.service /etc/systemd/system/carpot-*.timer /etc/sudoers.d/carpot-data-studio /etc/logrotate.d/carpot-data-studio
#   systemctl daemon-reload     (каталоги /srv/carpot* з даними не видаляти)
