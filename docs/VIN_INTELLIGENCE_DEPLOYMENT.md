# VIN Intelligence — розгортання на Debian (версія 1.1)

**Стан: на d13-srv нічого не розгорнуто.** Пакет готовий до встановлення власником через термінал.
Інструкція — `warehouse/deploy/vin-intelligence/README.uk.md` (входить в архів).

## 1. Сервер (read-only preflight власника, 2026-12-10)

Debian 13.8 · i7-12700K, 5 vCPU · RAM 19 ГіБ (доступно 12) · swap немає · `/` 24 ГіБ вільно ·
`/srv` 53 ГіБ вільно · Python 3.13.5 · PostgreSQL немає · порти 5440/8640 вільні · ZeroTier,
sshd (3340), nginx працюють · Tailscale немає · спільна папка `/media/sf_rem_share_install` 85 ГіБ.
Не змінюються: `carpot-data-studio-agent`, `carpot-price-worker`, `mysql`, `nginx`, ZeroTier.

## 2. Пакет `CarPot_VIN_INTELLIGENCE_DEBIAN.zip` (приватний, не в Git)

Збирається `warehouse/backend/vin_intelligence_service/tools/build_debian_package.py` з коміту гілки
(код і скрипти — точні blob'и git, LF), офлайн-wheel для CPython 3.13 / manylinux x86_64, оригінальні
vPIC backup, TAS, TARGA, `SHA256SUMS`. Перед пакуванням перевіряє: CRLF у скриптах, приватні VIN
клієнтів, шаблони секретів.

| Скрипт | Що робить | Захист |
|---|---|---|
| `00_preflight.sh` | лише читання: ОС, RAM, `/srv`, `/`, порти, контрольні суми, стан чужих служб | код 1 при блокері |
| `10_install.sh` | `postgresql-17` з Debian (без кластера `main`), venv з wheel офлайн, кластер `17/vinintel` з `pgdata` = `/srv/vin-intelligence/pgdata` (перевіряється `SHOW data_directory`), localhost + SCRAM (хибний пароль мусить бути відхилений), ролі, секрети, systemd-юніт **без запуску** | секрети створюються один раз і не перезаписуються; паролі — через stdin |
| `20_import_vpic.sh 2026_11` | SHA256 → `pg_restore --exit-on-error` у нову БД `vpic_2026_11` → права `vin_ro` → перевірка під `vin_ro`: ≥ 1 млн шаблонів, VOLVO XC90, відсутність права запису | активна версія не перезаписується; повтор лише з `FORCE=1` |
| `30_import_astra.sh astra-2026-12` | SHA256 → ідемпотентний імпорт `--no-activate` → перевірка під `vin_ro`: ≥ 100 тис. конфігурацій, ≥ 20 тис. масок, контроль DAF, 0 відхилених рядків | активний набір не перезаписується |
| `40_activate.sh 2026_11 astra-2026-12` | лише перевірені набори; атомарна заміна `runtime.env`, увімкнення служби, `50_healthcheck.sh`; при збої — автоматичний `60_rollback.sh` | |
| `50_healthcheck.sh` | `/health`, `/ready` (усі платні провайдери заборонені), 401 без токена, DAF 4x2 + Volvo B4204T27 | |
| `60_rollback.sh [--disable]` | попередні набори або зупинка служби | |
| `70_backup.sh`, `90_uninstall.sh` | маніфести / повне видалення з `CONFIRM=VIN-INTELLIGENCE` | |

Жодних `|| true`; `set -Eeuo pipefail` + ERR-trap; без `APPLY=1` скрипти лише показують команди.

## 3. Що фактично перевірено до встановлення

| Перевірка | Результат |
|---|---|
| `bash -n` усіх скриптів; LF; немає `|| true` | ✅ (+ CI: shellcheck) |
| Wheel для CPython 3.13 / manylinux x86_64 для всіх залежностей | ✅ 20 wheel, 8,2 МБ (psycopg-binary і pydantic-core — cp313) |
| Розпакування архіву, `SHA256SUMS` (65 записів) | ✅ 0 розбіжностей |
| Потік пакета на локальному PostgreSQL 17 (окрема БД): SCRAM-ролі, хибний пароль відхилено, `pg_restore --exit-on-error` 19 с, `spVinDecode` під `vin_ro`, запис під `vin_ro` заборонено, імпорт ASTRA з коду пакета 51 с, активація набору | ✅ |
| API з коду пакета в чистому venv лише з `requirements.txt`: `/health`, `/ready` 200, 401 без токена, DAF 16 конфігурацій 4x2 (88 мс), Volvo B4204T27 (235 мс) | ✅ |
| `apt`, `systemd`, `runuser`, CPython 3.13 runtime на Debian | ❌ не перевірено (немає Linux/WSL/Docker; завантаження CPython 3.13 заблоковане політикою дозволів) — перша перевірка на d13-srv: `00_preflight`, пробний прогін, `50_healthcheck` |

## 4. Мережа

Див. `warehouse/deploy/vin-intelligence/NETWORK.uk.md`. Рекомендовано наявний шаблон Tailscale-релея
Railway (`carpot-aleto-tailnet-proxy`, HTTP-проксі в tailnet) — потребує встановлення Tailscale на
d13-srv власником; Warehouse підтримує `VIN_INTELLIGENCE_PROXY`. ZeroTier з Railway недоступний без
TUN. nginx і брандмауер не змінюються; PostgreSQL слухає лише localhost.

## 5. Railway (лише читання)

warehouse-staging `telegram-bot`: розгортання `4c27b6f8-3aa5-41d9-8b47-a49d01155567` — SUCCESS,
коміт `ccb01d79`. Релеї `carpot-oracle-relay`, `carpot-aleto-tailnet-proxy`: образ
`tailscale/tailscale:stable`, userspace, HTTP-проксі. Значення змінних не читалися. Нічого не змінено.
