# Контракти інтеграцій CarPot CRM 1.0

Контракти пропонуються до узгодження з власниками Warehouse і Billing. CRM підключає лише операції, для яких джерело надає підтверджені повноваження, дані й результат.

## Наявні інтеграції

- Warehouse передає підписану проєкцію довідника через `GET /internal/control/warehouse-directory`. Проєкція дає компанію, ім’я та email власника, список учасників, тарифний стан, квоти й останню складську операцію. Вона не містить реєстру авто, складських карток, дати початку тарифного періоду, телефонів, маркера тестового акаунта чи VIN-метрик.
- CRM читає `GET /v1/staff/warehouse/{binding}` у Billing тільки для чинного підтвердженого зв’язку та ролі з фінансовим дозволом. Для staging-сервісу CRM у Railway змінні `CONTROL_CENTER_BILLING_URL` і `CONTROL_CENTER_BILLING_KEY` не задані. Увімкнення цього каналу потребує виділеної конфігурації та підтвердження власника Billing.
- Warehouse має клієнтські API гаража, складу, команди та Billing. Їхня авторизація прив’язана до користувача конкретного Workspace. Наприклад, Warehouse 1.0 використовує `GET/POST /api/v1/vehicles/{id}/removal` для вилучення авто з гаража за дозволом власника, з архівацією, списанням залишків і збереженням завершених продажів. Видалення тестових об’єктів є окремою операцією. Службовий ключ довідника не надає повноважень для цих API.
- Офіційний імпорт каталогу доступний за `/administration/catalogue/import` у Warehouse. Він вимагає дозволу адміністратора каталогу. CarPot Oracle Read Only перевірено через довідник виробників. Цей канал дає каталожну ідентифікацію й не надає CRM інвентарного, цінового чи адміністративного доступу.

## Загальні вимоги до службових API

- Warehouse і Billing видають окремі службові права на кожну операцію з розділів нижче. CRM виконує перевірку платформи та доступу до конкретної компанії й отримує стабільний `workspace_id` зі свого перевіреного зв’язку. Цільове джерело незалежно перевіряє дозвіл, середовище, цільовий Workspace та належність усіх об’єктів цьому Workspace. Для Billing обов’язковий поточний зв’язок `binding_id → workspace_id`.
- Передавати короткочасний підписаний доказ із `issuer`, `audience`, `environment`, `actor_id`, `permission`, `workspace_id`, `method`, `path`, `body_sha256`, `issued_at`, `expires_at`, `request_id`. Підпис охоплює канонічний query string для GET. Ключі цієї інтеграції відокремлені від чинного ключа довідника та клієнтських сесій.
- Для читання використовувати непрозорий `cursor`, прив’язаний до клієнта, фільтрів та сортування, і `limit` 1–50. Колекція повертає `{items,next_cursor,as_of}`. Невідоме поле дорівнює `null`. Порожній масив означає, що джерело підтвердило порожню вибірку.
- Записи приймають `Idempotency-Key`, видають `operation_id`, `result`, `version` і безпечний результат для перевірки. Для небезпечних дій джерело видає короткочасний `preview_id`, що фіксує актора, ціль, параметри й версію наслідків. Виконання вимагає `{preview_id,confirm:true,reason}`. Будь-яка зміна наслідків повертає `409` і вимагає нового перегляду. Повтор із тим самим ключем і тілом повертає той самий результат. Ключ із відмінним тілом повертає `409`.
- Результати помилок мають форму `{code,message,request_id}`. `403` означає відсутність права, `404` — ціль поза дозволеним контекстом або відсутня, `409` — конфлікт версії чи правил, `422` — невалідні параметри, `503` — джерело недоступне. Для невизначеного результату запису існує `GET /operations/{operation_id}` (або пошук за `Idempotency-Key` у тому самому контексті). Для асинхронної обробки `202` повертає `operation_id` зі станами `queued|running|succeeded|failed` і фактичними результатами.
- Кожне джерело атомарно фіксує успішну бізнес-операцію, результат і журнал або транзакційний outbox. CRM фіксує кореляцію, хто, коли, клієнта, об’єкт, результат, причину та безпечні зміни до/після. Доступ до перегляду журналу підпорядковується правам на клієнта й клас даних. Аудит не містить персональних секретів, повних платіжних реквізитів або вмісту службового підпису.

## Warehouse

Базовий шлях `/v1/staff/workspaces/{workspace_id}`. Назви прав нижче є пропозицією для зіставлення з чинною моделлю.

| Метод і шлях | Дозвіл | Контракт |
| --- | --- | --- |
| `GET /vehicles?q&cursor&limit`, `GET /vehicles/{id}` | `vehicles.read` | `{id,make,model,year,vin,donor_number,modification,parts_count,status,version}`. Lookup за маркою, моделлю, VIN або номером донора. |
| `POST /vehicles`, `PATCH /vehicles/{id}` | `vehicles.write` | Створення приймає чинний `VehicleInput` зі схеми Warehouse 1.0, редагування — `{changes,version}`, де `changes` містить лише поля, які приймає чинне `PUT /api/v1/vehicles/{id}`. Використати механізми Warehouse для зв’язку з каталогом, перевірки VIN, дублікатів і тарифної квоти. Повернути картку з новою версією. |
| `POST /vehicle-actions/preview`, `POST /vehicle-actions` | `vehicles.archive`, `vehicles.remove` або `vehicles.test_purge` | Перший запит `{vehicle_ids,action:"archive\|remove\|test_purge"}` для 1–50 унікальних ID. Відповідь `{preview_id,expires_at,workspace_name,vehicles,effects,blockers}`; для кожного авто містить VIN або номер донора та фактичну зміну запасів, резервів і замовлень. Другий запит підтверджує саме цей preview. Для `remove` штатне зняття з гаража зберігає завершені продажі й журнал, а відправлені замовлення блокують операцію. `test_purge` дозволяється за підтвердженим маркером акаунта й об’єкта тільки в ізольованому тестовому середовищі та повторно перевіряється під час виконання. Групова дія повертає `items:[{id,state,code}]` зі статусом кожного об’єкта. |
| `GET /parts?q&vehicle_id&cursor&limit`, `GET /parts/{id}` | `inventory.read` | `{id,name,vehicle:{id,name,donor_number},oem,article,quantity,condition,price_minor,currency,reserved_quantity,available_quantity,status,version}`. Пошук за назвою, OEM, артикулом, автомобілем. Списки для конкретного авто використовують `vehicle_id`. |
| `POST /parts`, `PATCH /parts/{id}` | `inventory.write` | Створення приймає чинний `PartInput`, редагування — `{part,version}`, де `part` відповідає чинному `PartInput`. Перевіряється належність донора; зміни кількості виконуються складською операцією. |
| `POST /parts/{id}/operations`, `PATCH /parts/{id}/price` | `inventory.adjust`, `inventory.price` | `{type,quantity,reason,version}` або `{price_minor,currency,version,reason}`. Застосувати чинне ведення рухів, резервів та історії цін. Повернути `part` і підтверджений ідентифікатор руху або зміни. |
| `POST /part-actions/preview`, `POST /part-actions` | `inventory.archive` або `inventory.remove` | Preview `{part_ids,action:"archive\|remove"}` і виконання за загальними правилами. Відобразити залишки, резерви, пов’язані записи й блокування. |
| `GET /team?cursor&limit`, `POST /team/invitations`, `PATCH /team/{id}` | `team.read`, `team.invite`, `team.manage` | Запис учасника `{id,name,email,role,status,last_active_at,version}`. Запрошення `{email,role}`. Зміна `{role?,access_status?,version,reason}` через чинні командні ролі, обмеження доступу та кількість місць. Захистити власника від несанкціонованої зміни й завершувати сесії за чинними правилами. |
| `POST /team/{id}/recovery` | `team.recovery` | `{reason}`. Дозволений потік відновлення через штатний канал; повертає стан доставки без паролів і токенів. |
| `PATCH /profile`, `POST /access/preview`, `POST /access` | `workspace.profile.write`, `workspace.access.manage` | `{display_name?,contact_name?,contact_email?,contact_phone?,version,reason}` з чинним підтвердженням змін контактів. Для блокування чи відновлення preview `{action:"block\|restore"}` має повернути наслідки для сесій і доступу команди. |
| `POST /v1/staff/workspaces` | `workspace.create` | `{display_name,owner_name,owner_email,owner_phone?}`. Запускає штатну реєстрацію та підтвердження власника й повертає `{workspace_id,registration_state}`. |

Схеми `VehicleInput`, `PartInput` і `StockInput` зафіксовані у [Warehouse 1.0](https://github.com/TsPa33/telegram-bot/blob/971526d218c0c5955399de506a3dec67e8314b53/warehouse/backend/app/schemas/__init__.py).

### Довідник, VIN і каталог

- Розширення підписаного довідника додає опційні `snapshot.account_kind:"test"` із підтвердженого джерелом маркера, `snapshot.people[].phone` там, де телефон доступний, і `snapshot.access.period_start` як ISO 8601. Відсутність маркера не дає права очищати дані. Службовий акаунт заново перевіряється у Warehouse на кожне очищення. Раніше створені записи CRM залишаються придатними для пошуку й перегляду.
- `GET /v1/staff/workspaces/{workspace_id}/vin-usage?cursor&limit`, право `vin.usage.read`. Відповідь `{period_start,period_end,limit,new_used,remaining,cache_hits,items:[{at,result_code,cache_hit}],next_cursor,as_of}`. Дати й обсяг ліміту надходять від чинного обліку. `GET /v1/staff/vin/health`, право `vin.providers.read`, повертає `{available_tokens,low_balance,usage_by_workspace,errors,as_of}` з наявної телеметрії. Обидва маршрути використовують збережені дані.
- `GET /v1/staff/catalogue/status`, право `catalogue.read`. Відповідь `{offer_count,offer_with_oem_count,offer_with_price_count,last_successful_import_at,jobs,as_of}`. Історію імпорту та завантаження залишити на чинному офіційному маршруті Warehouse.
- Warehouse → CRM. В існуючому навігаційному місці платформи додати посилання «CarPot CRM» на URL відповідного середовища, який задає оператор. Вхід проходить через власну сесію CRM, без обміну токенами та без надання клієнтському обліковому запису адміністративних прав. Для staging URL веде на `/control/` чинного сервісу CRM.

## Billing

Джерело параметрів — `bot/billing/catalogue.py`, перевірене разом з Warehouse 1.0. Standard коштує 1 000 грн/місяць і надає 10 авто та 5 працівників. Premium коштує 4 500 грн/місяць і надає 50 авто та 10 працівників. Пакети на 1, 5 і 10 авто коштують 300, 1 200 і 2 000 грн відповідно. CRM отримує ці умови з Billing і показує підтверджені ефективні квоти Warehouse.

Базовий шлях `/v1/staff/warehouse/{binding_id}`.

- `GET /administration`, право `billing.entitlements.read`. Повертає `{workspace_id,subscription:{sku,status,starts_at,ends_at,vehicle_limit,employee_limit,version},products:[{sku,version,currency,price_minor,vehicle_limit,employee_limit}],eligible_actions,as_of}`. Billing повертає лише дозволені тарифні дії й авторитетні SKU.
- `POST /administration/preview`, право `billing.entitlements.manage`. Запит `{operation:"assign\|change\|extend\|slots\|trial\|grace",sku?,quantity?,effective_at?,requested_end?,expected_version}`. Відповідь `{preview_id,expires_at,before,after,effective_at,policy,requires_customer_checkout}`. Billing перевіряє поточний тариф, допустиму дату, наявні інтервали, політику слотів й обмеження пробного періоду. Якщо потрібна оплата, використовується штатний дозволений потік Billing.
- `POST /administration`, те саме право. Виконання за загальним контрактом повертає `{operation_id,result,change_id,subscription,delivery_state}`. Адміністративна активація має власний тип події й не створює запис про оплату. CRM показує нову квоту після підтвердженого оновлення авторитетної проєкції Warehouse. Оплати відображаються лише з чинного фінансового читання Billing.
