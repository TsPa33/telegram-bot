# Архітектура CarPot

[Поточні SHA і домени](CARPOT_CURRENT_STATE.md) · [Код і API](CARPOT_CODE_NAVIGATION.md) · [Бізнес-правила](CARPOT_MASTER_CONTEXT.md)

## Межі компонентів

```mermaid
flowchart LR
  user["Користувач Warehouse"] --> web["React / Vite / Nginx"]
  web --> wh["Warehouse FastAPI"]
  wh --> pg[("Warehouse PostgreSQL")]
  wh --> vin["VIN Resolution і спільний кеш"]
  vin --> pg
  vin --> providers["VIN-провайдери / Plan.Parts"]
  wh --> cat["Catalogue API"]
  cat --> mysql[("MySQL Catalogue")]
  cat --> relay["Oracle relay / tailnet"]
  relay --> src[("Джерельний MySQL")]
  mcp["Oracle Read Only MCP"] --> cat
  wh --> master["Master / PRD reconciliation"]
  master --> pg
  studio["Windows Catalogue Studio"] --> exports["Експорти й докази"]
  parser["Aleto worker / Oracle Linux"] --> exports
  parser --> sq[("Parser SQLite")]
  wh --> proxy["Aleto tailnet proxy"]
  proxy --> parser
  exports --> review["Імпорт, Review, Apply"]
  review --> pg
  tg["Telegram Bot / Garage"] --> tdb[("Bot Postgres і Redis")]
  tg --> bill["Global Billing"]
  bill --> bdb[("Фінансовий PostgreSQL")]
  bill --> liq["LiqPay sandbox або окремий платіжний контур"]
  wh --> ent["Підписані entitlements"]
  ent --> bill
  crm["Control Center FastAPI / staff"] --> cdb[("Окрема CRM БД")]
  crm --> wh
  crm --> bill
```

| Компонент | Відповідальність, стек і зберігання | Контракт і стан |
| --- | --- | --- |
| Warehouse | React/TypeScript, Vite, Nginx, FastAPI, SQLAlchemy, PostgreSQL/Alembic. Акаунти, донори, план, склад, замовлення, операції. | `/vehicles`, `/api/v1/vehicles/…`, `/health`. Обидва сервіси у staging. Функціональне приймання критичного масового сценарію відкрите. [Папка Warehouse](../../warehouse) |
| VIN Resolution / Plan.Parts | Нормалізація, різні довідники, PostgreSQL-кеш, provenance, quote/confirm, захист витрат. | `/api/v1/vehicles/vin/paid/{quote,confirm}`, каталог і ручний вибір. Платна інтеграція та кеш реалізовані. Чинні квоти та контрольні VIN у [поточному стані](CARPOT_CURRENT_STATE.md). [Вхід платного VIN](../../warehouse/backend/app/api/vin_paid.py) |
| Catalogue / Oracle Adapter | FastAPI, MySQL 8 для Catalogue, окремий read-only доступ до джерела через relay. Нормалізоване API модифікацій, графів, артикула й OEM. | `/api/v1/vehicles/directory`, `/api/v1/vehicles/source-graph`, `/api/v1/articles/oem` на розгорнутій ревізії Catalogue. Пасажирська та комерційна ідентичність розділені. [Розгорнутий API](https://github.com/TsPa33/telegram-bot/blob/3fcc2bac77db2f82b4074ce4ce3751699d4bad91/catalogue/app.py) |
| Master Catalogue / план | Python-сервіси й моделі Warehouse у PostgreSQL. Canonical type, українська таксономія, синоніми, PRD, конструктивні позиції та версійні зв’язки. | `dismantling-v3`, `unified-catalogue`, каталожні admin endpoints. Структура в staging, покриття і якість залежать від джерела й ревізії. [План](../../warehouse/backend/app/services/dismantling_plan_v3.py) · [Master runtime](../../warehouse/backend/app/services/master_catalogue_runtime.py) |
| Aleto Parser / Studio | Oracle Linux, Python 3.12, systemd, локальний SQLite і read-only upstream; Windows Studio із локальним зберіганням і експортом. | Warehouse `/api/v1/admin/aleto-worker`, worker `/healthz`, Studio import/review. Ланцюг існує, актуальна повнота оновлень і застосовність потребують перевірки. [Oracle deploy](../../warehouse/deploy/oracle/README.md) · [Studio](https://github.com/TsPa33/telegram-bot/tree/87085751e54740b582cb4aeabd8e9ef1e3a454d9/tools/local-aleto) |
| Import / нормалізація | Worker, PostgreSQL jobs, prepare → preview/review → apply; канонічні offer, price, application, path. | Catalogue admin jobs, Studio profiles, аудит якості. Розподіл частини даних за поколіннями потребує додаткових доказів. [Catalogue jobs](../../warehouse/backend/app/services/catalogue_jobs.py) · [Canonical catalogue](../../warehouse/backend/app/services/canonical_catalogue.py) |
| OEM / Price Guidance | Відбір PRD, OEM, стану та позиції; цінові групи поверх версійних даних PostgreSQL. | `dismantling-v3/items/{item_id}/references`. Фільтри впливають на покриття, price hint читається окремо від ціни продажу. [OEM](../../warehouse/backend/app/services/auto_oem.py) · [Довідка](../../warehouse/backend/app/services/plan_source_references.py) |
| Склад / авторизація | FastAPI SecureRoute, перевірка приналежності акаунту, ролі, entitlement gates. `Part`, `Category` і `Operation` у Warehouse PostgreSQL. | Bulk preview і commit, однорядкові складські операції, архівація, резерв і продаж. [Склад](../../warehouse/backend/app/services/inventory.py) · [Права й entitlement](../../warehouse/backend/app/services/entitlements.py) |
| Control Center | Окремий FastAPI, PostgreSQL, staff permissions, TOTP, audit trail, підписане читання Directory та Billing. | Preview, власна міграція і проєкція, окремий `/health`. CRM-дії з гаражем клієнта заплановані. [Архітектура CRM](../control-center/README.md) · [Preview](../control-center/ISOLATED_PREVIEW.md) |
| Global Billing | Python, PostgreSQL, ledger і права, межа сервісу, тестовий LiqPay. | Підписані entitlements/finance, sandbox checkout. Синтетична двосервісна перевірка існує, комерційне приймання платіжного контуру окреме. [Global Billing](../billing/global/README.md) · [Платежі sandbox](../billing/referrals-sandbox.md) |
| Telegram Bot | Aiogram, FastAPI для вебмаршрутів, asyncpg і Redis FSM. Legacy сценарії оголошень, ролей, Garage та підтримки існують паралельно з Global Billing. | `start.py`, `bot/main.py`, `bot/api/app.py`. Останній production deploy worker має статус FAILED, див. [поточний стан](CARPOT_CURRENT_STATE.md). [Bot](../../bot) |

## Потік створення донора та приймання деталей

```mermaid
sequenceDiagram
  actor U as Користувач
  participant W as Warehouse
  participant V as VIN cache / providers
  participant C as Catalogue / Oracle
  participant M as Master / PostgreSQL
  U->>W: Ввести VIN
  W->>V: Нормалізувати і перевірити кеш та докази
  opt Потрібна оплата і користувач підтвердив
    W->>V: Виклик Plan.Parts з обліком спроби
  end
  W->>C: Отримати докази модифікації й граф
  alt Доступна точна або явно обрана модифікація
    W->>M: Зіставити PRD, позиції, назви й зберегти план
  else Даних бракує або джерело недоступне
    W-->>U: Уточнення, ручний вибір або явний fallback
  end
  U->>W: Обрати позиції і переглянути підсумок
  W-->>U: Придатність, блокери, ETag і preview token
  U->>W: Підтвердити фактичну наявність і кількість
  W->>M: Атомарний запит, stock та журнал операцій
  W-->>U: Результат порції і залишок вибірки
```

Фонові import і Aleto jobs використовують різні процеси та сховища. CRM sync формує власну проєкцію з Warehouse і Billing та позначає неповні джерела. Billing приймає платіжні події за власними правилами ідемпотентності. Придатність джерельного рядка до складу перевіряється в транзакційному сервісі Warehouse. [Import worker](../../warehouse/backend/app/catalogue_audit_once.py) · [Aleto worker](../../warehouse/backend/app/aleto_worker.py) · [CRM sync](../../warehouse/backend/app/control_center/sync_worker.py) · [Billing](../../bot/billing) · [Bulk](../../warehouse/backend/app/services/dismantling_bulk.py)

## Інфраструктурні межі

- GitHub зберігає код, draft PR, Actions і точні commit SHA. Railway зберігає зв’язки service/environment, build root, Dockerfile, статус і фактичний deployment SHA. Для Warehouse використовується Railway GitHub source та окремі Dockerfile backend/frontend. [Actions](https://github.com/TsPa33/telegram-bot/actions) · [Railway Dockerfiles](../../warehouse/deploy/railway)
- Oracle Cloud і власний сервер є окремими від Railway. Репозиторій описує Oracle Linux host для parser/control, користувача сервісу, SSH/systemd, loopback і tailnet. Інвентар власного сервера поза цим runbook і поточний стан його SSH не підтверджено. [Oracle runbook](../../warehouse/deploy/oracle/README.md)
- Локальне Windows-середовище Studio працює з операторськими пакетами, окремим сховищем, експортами та Python/Qt. Диск `C:\CarPot\Catalogue` є робочим простором оператора. Поточна локальна інсталяція не оглядалась. [Windows Studio](https://github.com/TsPa33/telegram-bot/tree/87085751e54740b582cb4aeabd8e9ef1e3a454d9/tools/local-aleto)
- GitHub та Railway MCP дають доступ до репозиторію й метаданих розгортань. CarPot Oracle Read Only MCP має пошук виробників, моделей і модифікацій, граф, аудит, артикули та OEM. Цей конектор працює з каталожним джерелом. Доступ до приватного Warehouse PostgreSQL потрібен окремо. [Межі перевірки](CARPOT_CURRENT_STATE.md)
