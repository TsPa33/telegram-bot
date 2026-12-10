# CarPot VIN Intelligence — встановлення на Debian 13 (d13-srv)

Пакет ставить **окремий** приватний сервіс VIN Intelligence: власний кластер PostgreSQL 17
(`/srv/vin-intelligence/pgdata`, порт 5440, лише localhost, SCRAM) і API на `127.0.0.1:8640`.
MySQL, nginx, ZeroTier, `carpot-data-studio-agent`, `carpot-price-worker` **не змінюються**.
Платних запитів сервіс не робить. Секрети створюються на сервері й ніколи не потрапляють у Git.

## Вміст архіву `CarPot_VIN_INTELLIGENCE_DEBIAN.zip`

| Шлях | Що |
|---|---|
| `scripts/` | `00_preflight.sh` … `90_uninstall.sh`, `lib.sh`, systemd-юніт, `requirements.txt` |
| `app/` | код VIN Intelligence (лише потрібні модулі) |
| `wheels/` | Python-залежності для CPython 3.13 / Linux x86_64 (встановлення офлайн) |
| `data/` | оригінальний backup NHTSA vPIC, ASTRA TAS, ASTRA TARGA |
| `SHA256SUMS` | контрольні суми всіх файлів |
| `VERSION` | коміт гілки `feature/vin-intelligence-free-only` |

## Порядок (усе від імені root; без `APPLY=1` скрипти лише показують команди)

```bash
# 1. Скопіювати архів зі спільної папки на диск сервера (vboxsf має обмежені права)
sudo install -d -m 700 /srv/vin-intelligence-package
sudo cp /media/sf_rem_share_install/CarPot_VIN_INTELLIGENCE_DEBIAN.zip /srv/vin-intelligence-package/
cd /srv/vin-intelligence-package
sha256sum CarPot_VIN_INTELLIGENCE_DEBIAN.zip        # має збігтися з SHA256 у звіті
sudo python3 -m zipfile -e CarPot_VIN_INTELLIGENCE_DEBIAN.zip .
cd CarPot_VIN_INTELLIGENCE_DEBIAN

# 2. Перевірка сервера (лише читання). Код 0 — можна продовжувати.
sudo bash scripts/00_preflight.sh

# 3. Пробний прогін, потім встановлення (PostgreSQL 17, venv, кластер, ролі, секрети, юніт)
sudo bash scripts/10_install.sh
sudo APPLY=1 bash scripts/10_install.sh

# 4. Імпорт наборів даних (кожен перевіряється під runtime-роллю; не активується)
sudo APPLY=1 bash scripts/20_import_vpic.sh 2026_11          # ~1–3 хв
sudo APPLY=1 bash scripts/30_import_astra.sh astra-2026-12    # ~1–2 хв

# 5. Активація + запуск + перевірка (при помилці — автоматичний відкат)
sudo APPLY=1 bash scripts/40_activate.sh 2026_11 astra-2026-12

# 6. Перевірка будь-коли
sudo bash scripts/50_healthcheck.sh
```

Очікуваний результат кроку 5: `HEALTHCHECK OK (http://127.0.0.1:8640)`, контроль DAF (≥10
конфігурацій ASTRA, 4x2) і Volvo (B4204T27), запит без токена → 401, усі платні провайдери
`allowed: false`.

## Секрети (створюються один раз, повторне встановлення їх не змінює)

* `/etc/vin-intelligence/secrets.env` (root, 600) — паролі ролей `vin_owner`, `vin_ro`.
* `/etc/vin-intelligence/api_tokens.env` (root, 600) — `VIN_INTELLIGENCE_TOKENS`; цей токен
  власник переносить у Railway як `VIN_INTELLIGENCE_TOKEN` (лише після погодження інтеграції).
* `/etc/vin-intelligence/owner.pgpass`, `/srv/vin-intelligence/.pgpass` — похідні від паролів.
* Ротація токена: дописати новий через кому в `api_tokens.env`, `systemctl restart vin-intelligence`,
  оновити Railway, потім прибрати старий.

## Ресурси (виміряно на копії даних)

vPIC 1,36 ГБ, ASTRA 0,53 ГБ, пакети PostgreSQL ~0,2 ГБ на `/`. Пам'ять: PostgreSQL
`shared_buffers=512MB`, API ≤ 1,5 ГБ (`MemoryMax`), 2 воркери; swap не потрібен. CPU ≤ 2 ядра
(`CPUQuota=200%`). Імпорт краще запускати, коли парсер / Price Worker не мають важкої роботи.

## Оновлення наборів даних

Нова версія імпортується поруч (`vpic_РРРР_ММ`, `astra-РРРР-ММ`), перевіряється й лише тоді
активується `40_activate.sh`. Попередня версія лишається для відкату (`ROLLBACK.uk.md`).

## Мережа

Див. `NETWORK.uk.md`. За замовчуванням API доступний лише на `127.0.0.1`; nginx і мережеві
налаштування пакет не змінює.

## Що не перевірено до встановлення

Скрипти перевірено синтаксично (`bash -n`), потік імпорту/ролей/SCRAM/API — на локальній копії
PostgreSQL 17 (Windows). Справжнє встановлення через `apt` і `systemd` на Debian 13 та запуск на
CPython 3.13 виконуються вперше на d13-srv: саме тому `00_preflight.sh`, пробний прогін і
`50_healthcheck.sh` зупиняють процес при першій помилці.
