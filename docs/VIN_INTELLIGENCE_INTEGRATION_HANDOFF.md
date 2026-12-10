# VIN Intelligence 1.0 — передача на інтеграцію (VIN-INT-16, не виконано)

## 1. Гілка та база

* Гілка `feature/vin-intelligence-free-only`, worktree `D:\CarPot\VIN_INTELLIGENCE_DEV`.
* База: `b5e917c4` (= `origin/feature/crm-vin-management` на момент старту).
* Staging працює на `ccb01d79` (#628 CP-01), який **новіший** за голову інтеграційної гілки на
  GitHub. Пробне злиття гілки на `ccb01d79` у тимчасовому worktree — **без конфліктів** (51 файл).
* Міграцій немає. Залежностей не додано (`httpx`, `psycopg`, `fastapi` вже є). Alembic heads і
  allow-листи фронтенду не змінюються.

## 2. Реєстр спільних файлів (точки інтеграції)

| Файл | Зміна | Ризик |
|---|---|---|
| `app/partsbond/transport.py`, `media.py` | `_paid_guard()` перед з'єднанням | платні тести потребують дозволу в тестовому процесі |
| `app/services/plan_parts.py`, `plan_parts_vin.py` | захист перед запитом / перед квитанцією | — |
| `app/services/vin_carapi.py`, `vin_europe.py`, `vin_vinstate.py`, `vin_vincario_trial.py`, `vin_vincario_balance.py` | захист | — |
| `app/services/partsbond_epc.py` | `paid_allowed()` = false, поки захист забороняє | кнопки покупки приховані |
| `app/services/vin_resolution_policy.py` | точність об'єму з запису; потужність гібридів; поля `axle_configuration`, `electrification` | регресійні тести додано |
| `app/services/vin_resolution.py` | контекст несе блок `intelligence`; `search()` делегує лише для такого контексту | старі контексти — без змін |
| `app/api/routes.py` | `POST/GET /vehicles/vin/decode`: гілка `if intelligence.enabled()` | вимкнено за замовчуванням |
| `tests/conftest.py`; модулі `unit_tests/test_plan_parts*.py`, `test_vehicle_lookup.py`, `vin_management_tests/test_partsbond_epc.py`, `test_vin_management.py` | дозвіл захисту лише в їхньому тестовому процесі (моковані транспорти). Нових `conftest.py` немає: другий `conftest` ламав `from conftest import signup` у спільному прогоні (виявлено Billing CI, виправлено) | — |
| `frontend/src/VehicleVinQuickAdd.tsx`, `VinCataloguePicker.tsx`, `OracleVehiclePicker.tsx`, `pages/Vehicles.tsx` | сценарії «не знайдено / недоступно / прогалина каталогу», «Повторити», «Перейти в каталог» з VIN та маркою | без нових стилів; лише існуючі компоненти |

Перетинів файлів із `feature/carpot-catalogue-v2` (D:\CarPot_CATALOGUE_DEV), `hotfix/warehouse-partsbond-live`
та `origin/feature/carpot-data-studio` (109 файлів) — **немає**.

## 3. Порядок інтеграції (після завершення паралельної сесії, з погодження власника)

1. Узгодити базу: інтеграційна гілка має містити `ccb01d79` (зараз GitHub-голова `b5e917c4`).
2. Злити гілку парсера; потім цю гілку (конфліктів не очікується); прогнати CI `vin-intelligence.yml`,
   `warehouse-partsbond-intake.yml`, `crm-vin-management.yml`, повну регресію Warehouse.
3. Розгорнути VIN Intelligence API на Debian (`docs/VIN_INTELLIGENCE_DEPLOYMENT.md`), перевірити `/ready`.
4. У Railway (одне розгортання staging, з погодження): `WAREHOUSE_VIN_INTELLIGENCE=remote`,
   `VIN_INTELLIGENCE_URL`, `VIN_INTELLIGENCE_TOKEN`. Платні змінні не чіпати: захист уже в коді.
5. Перевірка staging: DAF → 3 → 8387; Volvo `YV4A22PK2G1092943` → збережений заводський пакет
   (прямий шлях) або 107555 після «не гібрид»; VIN без даних → «Перейти в каталог» із VIN;
   вимкнений Debian → «Повторити»; лічильники платних спроб у CRM не змінюються.
6. Відкат: `WAREHOUSE_VIN_INTELLIGENCE=off` (без розгортання коду).

## 4. Контракт для парсера / CP-01

VIN Intelligence не змінює парсер, CP-01, ціни, склад і білінг. Результат передається чинному
механізму: підписаний `choice` → `selected_candidate` → `source_identity` → `graph_plan` /
`persist_graph` (план розбору, OEM-ініціалізація як і раніше). VIN-сумісність деталей не
стверджується (`vin_fitment_verified: false`).
