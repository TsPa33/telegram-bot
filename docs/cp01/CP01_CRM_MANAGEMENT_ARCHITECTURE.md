# CP-01 — Керування Recognition Engine через CarPot CRM

Розділ CRM: **Управління даними → Part Recognition Engine**. У CP-01 реалізовано серверну частину (моделі, API, права, аудит); інтерфейс CRM не змінювався (див. §5).

## 1. API (Warehouse, префікс `/api/v1/platform/recognition`)

Усі маршрути — рівня платформи (`SecureRoute`, сесія + CSRF Warehouse), кожен обробник перевіряє дозвіл `app.recognition.access`. Записи в `route_registry.KNOWN_ROUTES` (28) і `permissions.route_permissions` (`/platform/recognition*` → перевірка в обробнику).

| Підрозділ CRM | Маршрути | Дозвіл |
|---|---|---|
| 1 Огляд | `GET /overview`, `GET /access` | analytics.view |
| 2 Джерела даних | `GET /sources` | analytics.view |
| 3 Завдання обробки | `GET/POST /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/{pause\|resume\|cancel\|retry\|step}` | dryrun.run (analyse/sample/compare_versions), jobs.run (інші) |
| 4 Результати | `GET /results` (фільтри: version_key, type_status, oem_status, manufacturer, model, catalogue, type_name, oem, q), `GET /results/{id}` (повні докази), `POST /recognise` (dry-run одного оголошення) | evidence.view / dryrun.run |
| 5 Конфлікти і невизначені | `GET /conflicts` | evidence.view |
| 6 Словники і синоніми | `GET /dictionaries` (лексикон з версією/sha256, групи еквівалентів) | analytics.view |
| 7 Правила | `GET /rules`, `POST /rules` (версія + sha256 + обґрунтування + тести), `POST /rules/{id}/{enable\|disable}` | rules.manage / dictionaries.manage |
| 8 Пропозиції Master | `GET /proposals`, `POST /proposals/generate`, `POST /proposals/{id}/{approve\|reject}` | evidence.view / jobs.run / proposals.approve |
| Пакети змін | `GET/POST /batches`, `POST /batches/{id}/{approve\|reject\|apply\|rollback}` | proposals.approve / changes.apply / changes.rollback |
| Feedback | `GET/POST /decisions` | evidence.view / proposals.approve |
| 9 Покриття | `GET /coverage` | analytics.view |
| 10 Якість | `GET /quality` (кожен показник: визначення, чисельник, знаменник, вибірка, версія) | analytics.view |
| 11–12 Історія / Аудит | `GET /audit` (category, entity_type/id, job_id, batch_id, actor_id) | audit.view |
| 13 Версії | `GET /versions` | analytics.view |
| 14 Звіти й експорт | `GET /export/results.csv` (дія аудитується) | reports.export |

## 2. Завдання (Job Manager)

Режими: `analyse` (без збереження), `sample` (обмежена вибірка, `params.limit`), `full`, `reprocess_unresolved`, `reprocess_conflicts` (за `params.previous_version_key`), `new_data` (`filters.observed_from`), `compare_versions`, `prepare_batch` (через `/batches`). Фільтри: manufacturer, model_key, catalogue, oem, article, year, observed_from, type_status, version_key — інші відхиляються (422), тож фільтр за `account_id` неможливий.

Кожне завдання: Job ID, стан, етап, ініціатор і тип актора, час створення/початку/кінця, heartbeat, total/processed/succeeded/conflicts/errors, швидкість, ETA, версія алгоритму і `version_key`, параметри, контрольна точка `(catalogue, article)`, підсумок за статусами, correlation_id.

Гарантії (перевірено тестами `tests/test_recognition_api.py`):
- **Ідемпотентність**: повторне створення з тим самим ключем повертає те саме завдання; результати upsert за `(source, catalogue, source_id, version_key)`.
- **Відновлення**: `running` із heartbeat старшим за 10 хв → `queued`, продовження після контрольної точки.
- **Pause/Resume/Cancel/Retry**: змінюють лише стан; крок завершує свою транзакцію; жоден режим не пише в каталоги/склад/ціни.
- **Ресурси**: один потік, крок 200 записів, пауза 0,5 с, 3 спроби. Воркер вимкнений, доки `WAREHOUSE_RECOGNITION_WORKER_ENABLED=true` на staging; інакше кроки запускає CRM (`POST /jobs/{id}/step`) або CLI.

## 3. Права доступу

| Роль (платформа) | Дозволи |
|---|---|
| platform admin (`WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS`) | усі |
| recognition_viewer | analytics.view, evidence.view, reports.export |
| recognition_auditor | + audit.view |
| recognition_operator | + dryrun.run, jobs.run |
| recognition_editor | + rules.manage, dictionaries.manage |
| recognition_approver | + audit.view, proposals.approve, changes.apply, changes.rollback |

Призначення: `WAREHOUSE_RECOGNITION_ROLES="<user id>:<role>,…"`. Клієнтські Owner/Administrator/Worker **нічого** не отримують (перевірено тестом: власник робочого простору — 403 на всіх маршрутах). Таблиці рушія глобальні й не містять даних робочих просторів, тому міжклієнтського витоку тут немає за конструкцією.

## 4. Інтеграція з CRM Control Center

CRM (`app/control_center`) вже звертається до Warehouse через `warehouse_peer`/`control_peer`. Підключення розділу: проксі-маршрути CRM → `/api/v1/platform/recognition/*` з тим самим механізмом сервісного токена, що й Data Studio. Не зроблено в CP-01: PR #624 зараз змінює `control/DataStudio.tsx` і `control/api.ts`, а редизайн CRM пакетом заборонений.

## 5. Інтерфейс CRM — рекомендований каркас (наступний етап)

Нова вкладка в `DataStudio.tsx` (після злиття #624) з підрозділами 1–14, у затвердженому стилі (UX-001..003, Day/Night, champagne MG accent, мобільні таблиці → картки). Пріоритет: Огляд, Завдання, Результати з панеллю доказів, Конфлікти, Пропозиції з пакетним затвердженням, Аудит.
