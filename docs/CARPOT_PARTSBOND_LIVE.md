# PartsBond у формі «Додати автомобіль» (hotfix/warehouse-partsbond-live)

## Як це працює

1. Користувач вводить VIN і натискає «Визначити автомобіль». Спочатку перевіряється спільна база CarPot: пакет заводського каталогу, збережена відповідь VIN, імпорт, Plan.Parts.
2. Якщо даних немає і акаунт має платний доступ, з’являється кнопка «Отримати дані PartsBond» з ціною 80 кредитів. Один клік відповідає одному запиту.
3. Після вибору модифікації форма показує стан заводського каталогу:
   - каталог є в базі: нових запитів не буде;
   - відповіді збережено повністю, пакета ще немає: обробка без запитів;
   - каталогу немає або він неповний: прапорець «Завантажити каталог…» із кількістю кредитів.
4. «Додати автомобіль» запускає фонову обробку (`partsbond_epc.run`). Форма показує реальні етапи, а під час завантаження вузлів — лічильник, наприклад 150/299.
5. Після обробки пакет зберігається через `vehicle_source.store`, і чинний `catalogue_contract` формує план розбору (`vehicle_source.attach/enrich`).

Якщо обробку зупинено (бюджет, ліміт, відмова постачальника, розрив зв’язку), уже отримані відповіді лишаються в базі. Форма пропонує:
- продовжити з місця зупинки;
- звірити баланс (для запиту без відповіді);
- додати автомобіль із уже отриманими вузлами;
- додати автомобіль без каталогу.

## Зберігання (без міграцій)

Усі рядки — `vin_evidence_snapshots`, provider `partsbond`, без власника; спільні для всіх робочих просторів.

| source | contract_version | що зберігається |
|---|---|---|
| `partsbond_raw` | `r` + ключ запиту | сира відповідь (gzip+base64, sha256), метод, параметри, кредити, походження; або резерв `pending` / `uncertain` / `refused` / `released` |
| `partsbond_epc_job` | `epc-job-v1` | етап, вузли loaded/total, витрачено, причина зупинки |
| `partsbond_catalogue` | `pb-catalogue-v1` | нормалізований каталог: дерево, рядки, схеми, план, статистика |
| `partsbond_settings` | `pb-settings-v1` | перевірені рішення для VIN (є для контрольного Volvo) |
| `partsbond_mapping` | `pb-mapping-v1` | приватні правила зіставлення назв (VIN 0…0) |
| `vehicle_source` | sha пакета | пакет для плану розбору (як і раніше) |

Автомобілі, план, склад, ціни й фінанси лишаються в робочому просторі, який їх створив.

## Перемикачі (warehouse-staging, сервіс `telegram-bot`)

| Змінна | Значення |
|---|---|
| `WAREHOUSE_VIN_PARTSBOND_LIVE` | `true` |
| `WAREHOUSE_VIN_PARTSBOND_OPEN_ID`, `WAREHOUSE_VIN_PARTSBOND_API_TOKEN` | задано (значення не публікуються) |
| `WAREHOUSE_VIN_PARTSBOND_ACCOUNTS` | `actor_id:workspace_id` власника (Pavlo) |
| `WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS` / `_DAILY_LIMIT` | 240 / 10, але діє бюджет CRM (див. нижче) |
| `WAREHOUSE_VIN_PARTSBOND_EPC_DAILY_REQUESTS` | не задано: обмежує лише бюджет у кредитах |
| `WAREHOUSE_VEHICLE_SOURCES_ENABLED` | `true` |
| `WAREHOUSE_VIN_LOCAL_ONLY` | не задано; на staging публічні VIN-джерела вимкнено (`is_staging`) |
| `WAREHOUSE_PARTSBOND_DAILY_LIMIT`, `WAREHOUSE_PARTSBOND_WORKSPACE_DAILY_LIMIT` | 0; кодом не використовуються |

Бюджет CRM (`crm-settings-v1`) має пріоритет над змінними. Один бюджет покриває і VIN (80 кредитів), і запити каталогу (1 кредит). Запит без відповіді лишається зарезервованим, доки власник не звірить баланс: «не списано» повертає кредит, «списано» залишає його витраченим.

## Команди (на сервері)

```
python -m app.services.partsbond_epc import ROOT VIN [SETTINGS.json [EVIDENCE.json]]   # відповіді, збережені раніше
python -m app.services.partsbond_epc survey - VIN                                       # лише читання
python -m app.services.partsbond_epc estimate VINS.csv                                  # лише читання: що є і скільки коштує решта
python -m app.services.partsbond_epc fetch VIN MAX_CREDITS ACTOR_ID                     # платно, лише з погодженим бюджетом; без авто та пакета
```

## Тариф

VIN — 80 кредитів, група, гілка або вузол — 1 кредит (за консоллю постачальника). Повний Volvo XC90 II: 1 + 1 + 44 + 411 запитів, тобто 536 кредитів.

## Відкат

- Без відкату коду: прибрати `WAREHOUSE_VIN_PARTSBOND_ACCOUNTS` — платні запити зупиняться, збережені дані лишаться доступними.
- Код: повернути `telegram-bot` і `confident-sparkle` на попередній коміт. Нові рядки старий код ігнорує.
