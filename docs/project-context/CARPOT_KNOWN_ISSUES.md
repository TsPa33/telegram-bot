# Відомі дефекти, обмеження і докази

[Статус розгортань і перевірок](CARPOT_CURRENT_STATE.md) · [Беклог](CARPOT_RELEASE_BACKLOG.md)

## P0. Масове оприбуткування донора №45

Виправлення і регресійні тести розгорнуто на Warehouse staging у `0ce28d2c`. Повторне приймання контрольного донора відкрите. Попередній фактичний звіт зафіксував 39 конфліктів категорій і нуль деталей після невдалого bulk. Точний текст помилки — «Категорію змінено або архівовано. Перевірте каталог перед оприбуткуванням». [Показники аудиту](CARPOT_CURRENT_STATE.md) · [Draft #605](https://github.com/TsPa33/telegram-bot/pull/605)

### Підтверджені механізми

- `category_node` ідентифікує запис за акаунтом, джерелом і ключем; довгі ключі нормалізуються однаково. Повертає 409, коли запис архівовано, має невідповідний kind або іншого parent. Попередній алгоритм спочатку будував шлях за поточними даними. Якщо з’являвся ще один однойменний активний кандидат, вибір міг зміститися й створити помилкове розходження зі збереженим parent. [Перший fix](https://github.com/TsPa33/telegram-bot/commit/7d6f67cd2f98d4bafac1be4c7b122e047066e1e9) · [category_chain](../../warehouse/backend/app/services/dismantling.py)
- Поточний алгоритм віддає перевагу збереженому keyed leaf і його parent. Дозволена стара форма `category → part` з `subcategory_id=NULL`, зберігається й `category → subcategory → part`. Для нового шляху застосовуються детерміновані правила; окремо враховується UUID Aleto v1. Відхиляються архівовані, чужі, відсутні або недопустимі зв’язки. [Legacy placement fix](https://github.com/TsPa33/telegram-bot/commit/81859f7155140fd9d7e84f99b67dbdd568e33bdb) · [Receipt tests](../../warehouse/backend/tests/test_receipt_category_chain.py)
- Один bulk receipt виконує відбір, перевірку `etag`/`preview_token`, підтвердження наявності, записи категорій/складу й операцій у межах однієї транзакції. UI ділить receipt на порції по 100, інші дії до 1 000. При помилці пізнішої порції слід звірити коміти попередніх. Повтор того самого ключа з тим самим payload повертає записаний результат, повтор з іншим payload повертає 409. [Bulk service](../../warehouse/backend/app/services/dismantling_bulk.py) · [Replay/finish](../../warehouse/backend/app/services/dismantling_plan_v3.py) · [Порції](../../warehouse/frontend/src/bulkDismantling.ts)

Індивідуальні причини всіх 39 конфліктів лишаються непідтвердженими. У staging треба зняти для кожного зіткнення джерело, збережений ключ, `kind`, `parent_id`, архівацію й акаунт. Масове переприв’язування чи ігнорування 409 загрожує переміщенням діючих карток, втратою ієрархії, міжакаунтним витоком і змінами історії. [Моделі](../../warehouse/backend/app/models/__init__.py) · [Правила](CARPOT_AI_DEVELOPER_RULES.md)

## P0–P2. Інші відкриті проблеми

| Дефект або обмеження | Доказ і наступна перевірка |
| --- | --- |
| Точна модифікація залежить від VIN-доказів | Для другого XC90 та DAF немає підтвердженого VIN→ID. Зберегти ручний вибір, namespace, provenance і контрольоване відновлення прив’язки. [Контрольні VIN](CARPOT_CURRENT_STATE.md) · [Підбір](../../warehouse/backend/app/services/vin_catalogue_matching.py) |
| Commercial граф DAF не підтверджено | Довідникова модифікація й аудит артикулів доступні, запит графа повернув помилку. Повторити авторизоване read-only читання та діагностувати relay/API. [Контрольний випадок](CARPOT_CURRENT_STATE.md) · [Catalogue PR](https://github.com/TsPa33/telegram-bot/pull/584) |
| Артикули/OEM не мають повного покриття | У звіті №45 113 рядків з артикулами й 78 з доказовими OEM. На живій картці після bulk підтвердити provenance, видимість артикулів і відсутність вигаданих або занадто загальних номерів. [Receipt OEM](../../warehouse/backend/app/services/auto_oem.py) · [References](../../warehouse/backend/app/services/plan_source_references.py) |
| Цінове покриття низьке, покоління XC90 не відновлено | 9/178 рядків мали рекомендовану ціну. 6 599 загальних XC90 пропозицій мають позитивну ціну та OEM, але у перевіреній вибірці немає року й покоління. Виправлення side gate розгорнуто, ефект на поточному донорі ще не виміряно. [Аудит](CARPOT_CURRENT_STATE.md) · [Side regression](../../warehouse/backend/tests/test_plan_source_position.py) |
| Ліцензія Plan.Parts | Міжклієнтське використання та допустимість повторної видачі сирих джерельних даних потребують підтвердження умов або письмової домовленості. Платіжний і кешовий код не є доказом ліцензії. [Контрольна точка](../CARPOT_VIN_ORACLE_MASTER_ALETO_STABILIZATION_CHECKPOINT.md) |
| CRM garage admin і підписки | Staff preview і синтетичний Billing gate є. Реальна оплата, entitlement після callback і контрольовані CRM-операції над гаражем мають власні етапи приймання. [CRM release](../control-center/Checkpoint_006_Release.md) · [Billing sandbox](../billing/referrals-sandbox.md) |
| Production worker | Останній Railway deployment FAILED, корінь домену дав 404. Railway діагностує проблему mise з attestation для Python 3.11.9. Активний runtime і працездатність маршрутів бота потребують перевірки. [Production inventory](CARPOT_CURRENT_STATE.md) |
