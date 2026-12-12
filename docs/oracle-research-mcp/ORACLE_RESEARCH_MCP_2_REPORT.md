# CarPot — Oracle Research MCP 2.0: звіт

Дата: 2026-12-11. Гілка: `feature/carpot-oracle-research-mcp-2.0` (від `feature/carpot-oracle-live-graph-20261126`, `b31d0da7`; на цьому коді працює `catalogue-api` у `catalogue-staging`, задеплоєно `3fcc2bac`).
Commit `aea79947`, Draft PR #636, CI — див. §15.

> **Статус (оновлено 2026-12-11, після погодження власника).** Research adapter (VM) і Research MCP 2.0 (Railway, `catalogue-staging`) **розгорнуто й перевірено** реальним мережевим шляхом MCP → relay → Tailscale → adapter → MySQL `carpot_research_ro`. MCP URL: `https://carpot-oracle-research-mcp-catalogue-staging.up.railway.app/mcp`. Deployment `86e12ce7-cbb3-407f-a979-bb115acde66f`. Залишився лише OAuth-вхід власника в браузері (див. §17). Чинний MCP, adapter `:8081`, catalogue-api і production не змінювались.

---

## 1. Вихідний стан системи (аудит)

| Компонент | Факт (перевірено 2026-12-11) |
|---|---|
| `carpot-catalogue-mcp` (Railway, `catalogue-staging`) | Bun function `function-bun:1.4.4`, код **лише в base64 у `startCommand`** (не в git), версія `0.1.1`, 11 інструментів, Auth0 `dev-s0r50f266n8esy55`, audience `https://carpot-catalogue-api`, перевірки `sub == ALLOWED_SUB`, `azp → audience`, `scope` + `permissions` містять `catalogue:read`. Проксі на `catalogue-api` з `X-Catalogue-Key`, тайм-аут 20 с, ліміт 200 000 символів. |
| `catalogue-api` | `TsPa33/telegram-bot`, гілка `feature/carpot-oracle-live-graph-20261126`, commit `3fcc2bac`, `/catalogue`, gateway `oracle_gateway.py` (staging-only, fail-closed, проксі лише `carpot-oracle-relay.railway.internal:1055`). |
| `carpot-oracle-relay` | `tailscale/tailscale:stable`, HTTP-проксі в tailnet. |
| Oracle VM `carpot-oracle` (Oracle Linux 9.8, 2 vCPU, 10.9 GB RAM) | MySQL **8.4.13** тільки на 127.0.0.1; adapter `0.4.4` (`/opt/carpot/oracle-adapter/app.py`, **ідентичний** файлу гілки) на 127.0.0.1:8081, systemd з hardening, `CPUQuota=25%`; `tailscale serve` → `https://carpot-oracle.tailf95906.ts.net` (tailnet only). |
| MySQL-ідентичність adapter | `carpot_catalogue_ro@127.0.0.1`: `USAGE` + `SELECT` на **13** таблиць (`article_cross`, `article_links`, `article_oe`, `commercial_vehicle_attributes`, `commercial_vehicle_pds`, `commercial_vehicles`, `manufacturers`, `models`, `passanger_car_attributes`, `passanger_car_pds`, `passanger_cars`, `prd`, `suppliers`). Глобально: `read_only=0`, `local_infile=0`, `secure_file_priv=/var/lib/mysql-files/`, `slow_query_log=0`, `performance_schema=1`, buffer pool 4 GiB. |
| БД `td1q2018` | 60 таблиць (у первинній версії звіту помилково вказано 61). Найбільші: `article_li` ~222 M, `article_links` ~215 M, `passanger_car_pds` ~148 M, `article_cross` ~67 M, `commercial_vehicle_pds` ~23 M, `article_oe` ~20 M (оцінки `TABLE_ROWS`). Активних імпортів немає (processlist). |
| Регресія чинного MCP | Усі 11 інструментів викликано через підключений конектор; результати дійсні (напр. `vehicle_audit` 107555 → 113 типів / 372 OEM; `oem_by_article` 1/20064/120 → 272440, 31256231, 31256232). |
| Попередній Benchmark | `D:\Завантаження\CarPot_Oracle_Parts_Benchmark.py` 1.0.0 + `D:\CarPot\Oracle_Benchmark\*`. Цифри у файлах звітів збігаються з наведеними в ТЗ (19990: 355 / 2589 / 3144 / 408,31 мс; 107555: 113 / 372 / 409 / 155,97 мс). **Benchmark виконувався через `sudo mysql` (root)**. |

## 2. Виявлені проблеми

1. Код робочого MCP існує лише у змінній Railway (`startCommand`), без історії в git і без тестів.
2. Немає окремого дослідницького MySQL-користувача. Попередній Benchmark працював від root.
3. `article_li` (~222 M рядків) **не має індексу за `linkageId`**: з боку автомобіля це джерело на робочій БД недоступне.
4. `article_links` не має складеного індексу `(linkageid, linkagetypeid)`. Запити йдуть за `linkageid`, тип фільтрується після читання.
5. **Форматні дублікати OEM** масові. У 15 легкових: 43 283 сирих унікальних OEM → 29 277 нормалізованих (**32,4 %** — різне форматування того самого номера, напр. `0 141 211` / `0141211`).
6. **Один OEM — кілька типів запчастин**: 4 726 випадків на 15 авто. Частина з них міжкатегорійні; це можуть бути комплекти або спільні OE-деталі, а можуть бути помилки джерела. Автоматично нічого не вирішується.
7. `SELECT DISTINCT productid, OENbr` без `BINARY` зливає варіанти, що розрізняються лише регістром або колацією. Для 19990 це 2588 замість 2589 OEM. Builder використовує `CAST(OENbr AS BINARY)`.
8. Тип зв'язку 7 — це ID виробника CV, окремий ID-простір. Числовий збіг `7030` з `commercial_vehicles.id` доказом сумісності **не є**.
9. Чинний adapter `/audit` повільніший за оптимізований builder: на тій самій вибірці медіана 650 мс проти 264 мс. Частково це пояснюється обмеженням `CPUQuota=25%` (кореляція, а не доведена причина).
10. Глобальний лічильник `Slow_queries` = 2 203 від старту сервера, але `slow_query_log` вимкнено. Дослідження повільних запитів можливе лише через `performance_schema` digests.

## 3. Архітектурні рішення

```
Claude Code ──OAuth (Auth0)──► research MCP 2.0 (Railway, новий сервіс, Python/Starlette)
                                 ├─ 11 legacy tools ─► catalogue-api ─► relay ─► adapter 0.4.4 (без змін)
                                 └─ research tools ──► relay (Tailscale) ─► research adapter (VM 127.0.0.1:8082,
                                                         tailnet :10000) ─► MySQL carpot_research_ro (SELECT-only)
```

* **Не дублювати інфраструктуру.** Використано наявні Auth0, relay, Tailscale та VM. Новий лише research adapter (окремий процес поруч із чинним) і новий MCP-сервіс. Чинні сервіси не замінюються.
* **SQL виконується поруч із БД** (VM, loopback). MCP не має з'єднання з MySQL.
* **Сумісність.** MCP 2.0 відтворює 11 старих інструментів 1:1: схеми, тексти помилок, ліміти, OAuth-перевірки. Тест `test_legacy_tools_unchanged` порівнює їх зі схемами, знятими з живого конектора.
* **Окремий OAuth-дозвіл** `catalogue:research` (і в `scope`, і в `permissions`) для всіх нових інструментів.
* **Каталоги:** алгоритм Benchmark (один індексний PDS-запит, один `article_links ⨝ article_oe`, батч назв `prd`), розширений до `evidence_v2`:
  * доказові лічильники (кількість артикулів і постачальників на кожен OEM);
  * бінарна унікальність OEM;
  * поля `part_confidence` / `oem confidence`;
  * збережено запчастини без OEM.

  Для порівняння доступні також `benchmark_v1` і `batched_legacy`.
* **Без витоку артикулів.** Артикули, постачальники та EAN не виходять із builder. Експорт містить лише категорію, назву, product_id, OEM (оригінал + нормалізований), рівень достовірності та джерело.
* **Повні каталоги з TecDoc у git не комітяться.** Це похідні дані TecAlliance, а права ще не погоджені. У `results/` лежать лише агрегати. Повні JSON — у `D:\CarPot_CATALOGUE_DEV_DATA\oracle_research_mcp2\`.

### Багаторівневий захист READ ONLY

| # | Рівень | Реалізація |
|---|---|---|
| 1 | MySQL-користувач | `carpot_research_ro@127.0.0.1`: `SELECT` потаблично на td1q2018 + 4 таблиці performance_schema, `MAX_USER_CONNECTIONS 4`, `MAX_QUERIES_PER_HOUR 60000` (`deploy/create_research_db_user.sh`). Код відмовляється працювати від `root`/`admin` і не з loopback. |
| 2 | Транзакція | `SET SESSION TRANSACTION READ ONLY` + `START TRANSACTION READ ONLY` + перевірка `@@transaction_read_only=1`, завжди `ROLLBACK` і закриття з'єднання. |
| 3 | AST | sqlglot (MySQL). Будь-яка помилка розбору означає відмову. Корінь лише SELECT / UNION / CTE. Заборонено: `Into`, `Lock`, `@@`, `@var`, `:=`, DDL/DML/`SET`/`CALL`/`DO`/`LOAD`/`HANDLER`. |
| 4 | Allowlist | Лише 60 таблиць td1q2018 (CTE-імена окремо). Інші схеми (`mysql`, `information_schema`, `performance_schema`, `sys`) заборонено. Функції — allowlist; `SLEEP`, `BENCHMARK`, `GET_LOCK`, `LOAD_FILE`, `USER()`, `RAND()` тощо відхиляються. |
| 5 | Лексика | Без коментарів (`/* */`, `/*! */`, `/*+ */`, `#`, `--`), без `\` і `"`. Параметри `:name` підставляються як екрановані літерали **до** розбору, тож перевіряється саме той текст, який виконає MySQL. |
| 6 | Множинні оператори | Рівно один оператор. |
| 7 | Час | `max_execution_time` 5 с (normal) / 30 с (deep). |
| 8 | Обсяг | `sql_select_limit`, сторінка ≤ 1 000 рядків, відповідь ≤ 0,9 МБ (adapter 1,5 МБ, MCP 1 МБ), клітинка ≤ 2 000 символів. |
| 9 | Plan gate | `EXPLAIN FORMAT=JSON` перед кожним SQL. Повний скан таблиці > 6 M рядків заборонено завжди (потрібна аналітична репліка). Скан > 1 M або вартість > 2 M вимагає `mode=deep`. Вартість > 60 M — відмова. |
| 10 | Паралельність | Важкі та deep-запити строго послідовні; звичайних не більше 3. |
| 11 | Rate / бюджет | 120 викликів/хв, 6 deep/хв, 1 800 с часу БД на годину для кожного викликача (adapter); 120/хв на `sub` (MCP). |
| 12 | Аудит | JSONL: хеш викликача, інструмент, SQL + sha256, статус, час. Ключі, токени та паролі не пишуться (тест перевіряє). |
| 13 | OAuth | Auth0 JWT RS256, issuer/audience/azp/sub, `catalogue:read` + `catalogue:research`; adapter — `X-Research-Key` (≥ 32 символів, `compare_digest`), лише tailnet і loopback. |

## 4. Повний перелік MCP-інструментів (50 = 11 legacy + 39 research)

**Legacy (11, без змін):** `search_manufacturers`, `search_models`, `search_modifications`, `vehicle_attributes`, `vehicle_prd`, `vehicle_audit`, `vehicle_articles`, `vehicle_oem`, `oem_by_article`, `oem_by_number`, `source_graph`.

**Research (39, дозвіл `catalogue:research`):**
- **Database Explorer:** `database_overview`, `list_tables`, `describe_table`, `list_indexes`, `table_statistics`, `sample_table`, `find_columns`.
- **SQL Research Engine:** `execute_readonly_sql`, `explain_sql`, `benchmark_sql`, `compare_queries`.
- **Relation Analyzer:** `find_relations`, `trace_product`, `trace_oem`, `trace_vehicle`, `compare_data_sources`, `analyze_linkage_types`.
- **Data Quality:** `analyze_duplicates`, `analyze_null_values`, `analyze_oem_conflicts`, `catalogue_coverage`, `compare_vehicles`, `analyze_orphan_records`, `manufacturer_coverage`.
- **Performance Lab:** `database_health`, `server_metrics`, `index_efficiency`, `slow_query_analysis`, `benchmark_catalogue`.
- **Catalogue Builder:** `vehicle_parts_catalogue`, `engine_parts_catalogue`, `axle_parts_catalogue`, `full_vehicle_catalogue`, `normalize_oem`, `export_catalogue`, `read_export`, `batch_vehicle_audit`.
- **Дослідження та службові:** `select_sample`, `research_limits`.

Типи зв'язків (перевірено на даних):

| Тип | Ціль | Статус |
|---|---|---|
| 2 | `passanger_cars.id` | перевірено |
| 16 | `commercial_vehicles.id` | перевірено |
| 14 | `engines.id` | перевірено |
| 19 | `axles.id` | перевірено |
| 777 | `motorbikes.id` | перевірено |
| 7 | ID виробника CV | окремий ID-простір |
| 13 | `linkageid=0` | універсальні зв'язки |

## 5. Приклади реальних запитів (виконано на td1q2018)

```json
{"tool":"execute_readonly_sql","arguments":{"sql":"SELECT r.assemblygroupdescription AS category, COUNT(DISTINCT p.productid) AS part_types FROM passanger_car_pds p JOIN prd r ON r.id = p.productid WHERE p.passangercarid = :car GROUP BY r.assemblygroupdescription ORDER BY part_types DESC","params":{"car":107555},"page_size":10}}
```
→ 10 рядків, plan cost 409, EXPLAIN 5,8 мс, SQL 2,3 мс.

```json
{"tool":"compare_queries","arguments":{"queries":[{"label":"distinct_pairs","sql":"SELECT DISTINCT l.productid, CAST(o.OENbr AS BINARY) ..."},{"label":"group_by_pairs","sql":"SELECT l.productid, CAST(o.OENbr AS BINARY) ... GROUP BY ..."}],"repeats":5}}
```
→ обидва варіанти дають ідентичні множини (409 пар, однаковий sha256), медіана близько 34 мс.

Відмови, отримані на реальній БД:
- `SELECT COUNT(*) FROM article_links` → `plan_rejected / large_table_scan` (повний скан індексу на ~215 M рядків);
- `SELECT SLEEP(3)` → `sql_rejected / forbidden_function`;
- `SELECT * FROM mysql.user` → `sql_rejected / forbidden_schema`;
- `table_statistics article_links exact` → точний підрахунок відхилено з поясненням; для `passangercarid=19990` точне значення 7 155 рядків за 1,7 мс.

## 6. Результати тестування

| Набір | Результат |
|---|---|
| SQL security (`test_oracle_research_guard.py`) | **85/85**: дозволені SELECT/CTE/UNION/JOIN/GROUP BY/віконні функції/параметри; відхилено 60 небезпечних конструкцій (DML, DDL, GRANT/REVOKE, CALL, DO, SET, LOAD DATA, HANDLER, LOCK TABLES, SLEEP, BENCHMARK, GET_LOCK, LOAD_FILE, INTO OUTFILE/DUMPFILE/@var, FOR UPDATE/SHARE, LOCK IN SHARE MODE, множинні оператори, усі види коментарів, `/*!…*/`, хінти, `@@`, `@a:=`, чужі схеми, backslash, `"`, `JSON_TABLE`, `PROCEDURE ANALYSE` …), 6 SQL-ін'єкцій через параметри. |
| Engine (`test_oracle_research_engine.py`) | **14/14**: структура каталогу на всіх 3 алгоритмах, відсутність артикулів у виводі, запчастини без OEM збережено, нормалізація OEM, plan gate, rate limit / бюджет / послідовність важких запитів, експорт і захист від path traversal, валідація аргументів, відмова від root і не-loopback, READ ONLY + ROLLBACK, статистика, автентифікація adapter, аудит без секретів. |
| MCP (`test_oracle_research_mcp.py`) | **7/7**: 11 legacy-схем ідентичні живому MCP; OAuth (без токена, чужий ключ, прострочений токен, чужий iss/aud/sub/azp, без scope/permissions → 401/403); fail-closed поза `catalogue-staging`; маршрутизація legacy → catalogue-api; research вимагає `catalogue:research` в scope **і** permissions; заборонений проксі; ліміти тіла запиту. |
| Усі тести `catalogue/tests` (регресія наявних adapter/gateway/catalogue) | **195/195** локально (Python 3.12). |
| Live acceptance на td1q2018 (`results/live_check.json`) | 45 перевірок: **40 ok**, 3 очікувані захисні відмови, 2 відмови через права (`engine_pds`/`axle_pds` не видано `carpot_catalogue_ro`). |
| Доказ відсутності прав запису (на рівні MySQL, guard навмисно обійдено) | `INSERT` у неіснуючу таблицю → **1142**; `UPDATE … WHERE 1=0` → **1142**; `CREATE TEMPORARY TABLE` → **1792** (READ ONLY transaction). `all_refused=true`. |

**Чесна примітка щодо ідентичності.** Live-перевірки й дослідження виконано від імені **чинного** `carpot_catalogue_ro` (пароль не виводився, файл env не читався у вивід), бо створити `carpot_research_ro` не дозволено. Тому інструменти, яким потрібні дерева, `article_prd`, `articles`, `engine_*`, `axle_*`, `article_li` та performance_schema digests, повернули `unavailable (MySQL 1142)`. Ці значення не вигадано. Повна функціональність стане доступною після виконання `create_research_db_user.sh`.

## 7. Результати Benchmark

### 7.1 Перевірка попередніх показників (регресія, 10 повторів, `evidence_v2`)

| Авто | Oracle ID | Типів | З OEM | Сирих OEM | Нормалізованих OEM | Пар запчастина–OEM | Медіана, мс (min–max) | CV % |
|---|---|---|---|---|---|---|---|---|
| Volvo XC90 I D5 AWD | 19990 | **355** | 270 | **2 589** | 1 882 | **3 144** | 327,6 (315,8–335,1) | 1,9 |
| Volvo XC90 II T6 AWD | 107555 | **113** | 80 | **372** | 316 | **409** | 50,7 (50,0–51,5) | 1,1 |
| Volvo XC60 II 2.0 D4 AWD | 126478 | 63 | 43 | 214 | 192 | 216 | 17,6 (16,9–20,5) | 5,8 |

Кількості **повністю збігаються** з Benchmark від 11.12.2026. Час нижчий (408 → 328 мс, 156 → 51 мс), бо новий вимір не включає старт `mysql` CLI. Це різний обсяг вимірювання, а не прискорення того самого процесу.

### 7.2 Вантажні (окремо, 10 повторів)

| Авто | ID | Типів | З OEM | Сирих OEM | Нормалізованих | Пар | Медіана, мс |
|---|---|---|---|---|---|---|---|
| Mercedes-Benz Atego 2 712/713 | 8406 | 380 | 356 | 5 857 | 4 396 | 6 371 | 210,0 |
| DAF XF 105 FT 105.460 | 8387 | 434 | 394 | 3 663 | 2 305 | 4 119 | 189,2 |

Вантажні не змішуються з легковою статистикою. Для обох по 3 типи є лише в article links, без PDS.

### 7.3 Стратифікована вибірка: 15 легкових, 150 циклів

**Алгоритм вибірки** (відтворюваний, `studies/passenger_15.json`):
1. Кандидати — модифікації моделей виробника з прапорцем `ispassengercar`; рік початку випуску (інтервал модифікації, інакше моделі) потрапляє в період 2000–2004, 2005–2009 або 2010–2018.
2. Порядок — `sha256('carpot-orm2-20261211:'+id)`.
3. Береться перший кандидат, що має PDS і article links. Від однієї моделі виробника — одна модифікація.
4. **Розмір каталогу не є критерієм відбору.**

Виключено одного кандидата: Volvo 33822 (V50 2.0 FlexFuel, 2010), бо модель уже потрапила у вибірку. Виробники в Oracle: `VW`=121, `BMW`=16, `TOYOTA`=111, `RENAULT`=93, `VOLVO`=120.

| Виробник | Рік | ID | Модель / модифікація | Типів | З OEM | Покриття % | OEM сир. / норм. | Форм. дублі | 1 OEM→N типів | Медіана, мс | min–max | CV % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| VW | 2003 | 30657 | POINTER 1.6 | 13 | 13 | 100,0 | 99 / 99 | 0 | 0 | 9,1 | 8,4–9,7 | 3,8 |
| VW | 2006 | 27552 | SPACEFOX 1.6 | 153 | 134 | 87,6 | 1 784 / 1 551 | 227 | 71 | 95,2 | 94,4–96,8 | 0,7 |
| VW | 2013 | 100072 | GOLF VII Variant 1.4 TSI MultiFuel | 372 | 286 | 76,9 | 3 649 / 2 566 | 772 | 318 | 270,9 | 268,7–284,0 | 1,7 |
| BMW | 2002 | 17292 | 5 (E60) 530 d | 535 | 450 | 84,1 | 8 180 / 5 336 | 1 910 | 1 198 | 541,2 | 537,5–551,3 | 0,9 |
| BMW | 2008 | 31961 | X6 (E71, E72) M | 336 | 277 | 82,4 | 3 044 / 2 125 | 602 | 280 | 295,1 | 292,3–307,8 | 1,9 |
| BMW | 2012 | 59409 | 3 (F30) 320 i ED | 344 | 276 | 80,2 | 3 161 / 2 230 | 645 | 260 | 205,8 | 203,4–222,2 | 3,2 |
| TOYOTA | 2001 | 16026 | AVENSIS VERSO 2.0 | 281 | 231 | 82,2 | 5 915 / 3 648 | 1 751 | 285 | 420,0 | 416,5–457,0 | 3,0 |
| TOYOTA | 2008 | 124339 | LITEACE 1.5 4WD | 17 | 13 | 76,5 | 47 / 44 | 3 | 1 | 8,1 | 7,4–8,4 | 3,3 |
| TOYOTA | 2016 | 120259 | PROACE 1.6 D | 63 | 33 | 52,4 | 136 / 114 | 21 | 0 | 28,0 | 27,7–28,8 | 1,2 |
| RENAULT | 2003 | 27977 | CLIO II 1.5 dCi | 460 | 371 | 80,7 | 4 894 / 2 859 | 1 271 | 629 | 452,3 | 448,6–459,7 | 0,8 |
| RENAULT | 2007 | 26545 | LOGAN I 1.6 | 342 | 268 | 78,4 | 3 817 / 2 238 | 1 036 | 428 | 452,1 | 448,2–465,1 | 1,3 |
| RENAULT | 2015 | 111757 | KADJAR 1.5 dCi 110 | 213 | 158 | 74,2 | 924 / 622 | 208 | 72 | 88,4 | 87,7–103,1 | 5,2 |
| VOLVO | 2004 | 18112 | V50 (MW) T5 AWD | 337 | 256 | 76,0 | 3 028 / 2 271 | 550 | 459 | 473,5 | 470,5–487,0 | 1,0 |
| VOLVO | 2007 | 23142 | S40 II T5 | 328 | 248 | 75,6 | 3 058 / 2 326 | 532 | 521 | 496,9 | 494,4–511,0 | 1,2 |
| VOLVO | 2013 | 100379 | V70 III D4 AWD | 263 | 194 | 73,8 | 1 547 / 1 248 | 226 | 204 | 176,0 | 173,8–177,4 | 0,8 |

Кількості стабільні в усіх 150 циклах (`counts_stable=True`). Повні дані: `results/passenger_15/` (`comparison.csv`, `runs.csv` — 150 циклів по етапах, `summary.json`, `sample.json`).

**Етапи (150 циклів, мс: min / медіана / середнє / max):**

| Етап | min | медіана | середнє | max |
|---|---|---|---|---|
| Повний цикл | 7,5 | 269 | 267 | 551 |
| SQL разом | 4,8 | 235 | 238 | 476 |
| Отримання запчастин (PDS + лічильники зв'язків) | 0,9 | 11,9 | 10,7 | 22,8 |
| Отримання OEM (`article_links ⨝ article_oe`) | 3,3 | 218 | 224 | 456 |
| Назви (prd) | 0,5 | 3,5 | 3,1 | 6,2 |
| Нормалізація | 0,1 | 6,9 | 6,7 | 21,7 |
| Групування | 0,1 | 4,2 | 3,8 | 11,4 |
| Формування JSON | 0,2 | 6,9 | 6,4 | 18,4 |

### 7.4 Локальний SQL vs adapter vs MCP (150 циклів, `results/transport_15/`)

| Шлях | Медіана, мс | p90 | Примітка |
|---|---|---|---|
| Локально in-process (повний каталог + JSON) | 270,3 | 496,1 | — |
| Research adapter, сервер (`adapter_ms`) | 264,1 | 490,7 | — |
| Research adapter, HTTP loopback (клієнт) | 288,4 | 516,4 | Накладні витрати HTTP+JSON: медіана **23,1 мс** (p90 39,3) на сторінці до 300 запчастин. |
| Чинний adapter `/audit` (loopback, лише підрахунки по категоріях) | 650,0 | 1 424,7 | Довідково: інший обсяг відповіді, `CPUQuota=25%`. |
| MCP round-trip | **недоступно** | — | Research MCP не розгорнуто, у сесії немає токена з `catalogue:research`. Поле `mcp_roundtrip_ms` вже вбудовано у відповіді MCP 2.0. |

## 8. Статистичний аналіз (n = 15; асоціації, **не причинність**)

| Питання | Результат |
|---|---|
| Наповненість ↔ рік | Кількість типів: ρ = −0,23 (p = 0,41) — **залежність не виявлено**. Покриття OEM: ρ = −0,71 (p = 0,007) — новіші модифікації в TecDoc 1Q2018 мають нижче покриття OEM. Нормалізованих OEM: ρ = −0,54 (p = 0,044). Медіани покриття: 82,2 % (2000–04), 78,4 % (2005–09), 74,2 % (2010–18). Ймовірне пояснення (гіпотеза): знімок 2018 року ще не накопичив крос-референсів для нових авто. |
| Наповненість ↔ виробник | Медіани типів: BMW 344, Renault 342, Volvo 328, VW 153, Toyota 63; Kruskal-Wallis H = 6,0 (df = 4, p ≈ 0,20). **Статистично не підтверджено** при 3 авто на групу. Низькі значення Toyota та VW відповідають конкретним моделям (LiteAce, ProAce, Pointer — ринкові або комерційні версії). |
| Швидкість ↔ кількість типів | ρ = 0,80 (p = 0,0008); OLS ≈ 1,09 мс на тип, R² = 0,75. |
| Швидкість ↔ кількість OEM | ρ = 0,82 (p = 0,0002); ≈ 0,072 мс на OEM, R² = 0,73. |
| Швидкість ↔ внутрішні зв'язки (рядки OEM-join) | ρ = **0,89** (p = 0,0002); ≈ 0,062 мс на рядок, R² = 0,76 — найсильніша асоціація. |
| Найважча операція | `article_links ⨝ article_oe` — **83,9 %** часу циклу; PDS 4,0 %; JSON 2,4 %; нормалізація 2,4 %; групування 1,4 %; назви 1,1 %. |
| Невикористані CarPot джерела | 47 із 60 таблиць не читаються поточним шляхом. Серед них: `article_li` (не індексовано за авто), `article_prd`, `articles`, `article_attributes`, `article_parts`, `article_nn`/`article_rn` (заміни номерів), `article_images`, `passanger_car_trees`/`commercial_vehicle_trees` (дерева категорій), `engine_pds`/`axle_pds` (двигуни та мости), `commercial_vehicle_axles`/`_engines`/`commercial_driver_cabs`/`commercial_vehicle_sub_types`, `*_qsi`. |
| Найкращий алгоритм без втрати даних | `evidence_v2` та `benchmark_v1` (JOIN в одному запиті) дають ті самі множини, що й `batched_legacy`. На 19990: 302 / 266 мс проти 413 мс у `batched_legacy`. `DISTINCT` і `GROUP BY` над парами дали ідентичні результати й однаковий час (близько 34 мс). `evidence_v2` трохи повільніший за `benchmark_v1` (лічильники доказів), натомість дає рівні достовірності. Для поточного шляху CarPot рекомендовано `evidence_v2`. |

## 9. Рекомендації щодо оптимізації CarPot

1. **Перевести каталоги чинного шляху на однозапитовий join** (`evidence_v2`) замість батчів по 100 (adapter 0.4.4). На тій самій вибірці медіана становить 264 мс проти 650 мс у `/audit`.
2. **Складений індекс `article_links(linkageid, linkagetypeid, productid)`**, а також індекс `article_li(linkageId)`. Їх варто створити **на аналітичній копії** (`ALTER` на робочій БД заборонено). Очікуваний вплив треба виміряти; зараз це гіпотеза, бо `ref` за `linkageid` уже читає лише рядки цього ID.
3. **Зберігати OEM як пару (оригінал, нормалізований ключ).** 32 % «унікальних» OEM — форматні дублі. Пошук OEM робити за нормалізованим ключем: окремий індекс або таблиця в CarPot, не в td1q2018.
4. **Позначати «1 OEM → N типів»** як потенційний комплект або конфлікт для ручного рішення. Не зливати автоматично.
5. **Задіяти невикористані джерела після видачі прав:** дерева категорій замість `assemblygroupdescription`; `engine_pds`/`axle_pds` для двигунів і мостів вантажних; `article_nn`/`article_rn` для ланцюжків замін.
6. **Аналітична репліка** для масових досліджень (`COUNT` по 200 M-таблицях, глобальні частоти OEM). Plan gate уже блокує ці запити на робочій БД.
7. Увімкнути `slow_query_log` можна лише за окремим рішенням: це глобальне налаштування, і я його не змінював.

## 10. Масштабування досліджень

`python -m oracle_research.study --config <json> --out <dir>`. Параметри:
- `kind`, `manufacturers`, `periods`, `per_cell`, `repeats`;
- `method` (`hash` | `lowest_id`), `seed`;
- `min_pds_rows`, `min_link_rows`, `distinct_models`;
- `algorithm`, `max_candidates_per_cell`, `max_objects` (≤ 1 000);
- або `objects` — фіксований регресійний список.

15 → 50 → 100 → 1 000 модифікацій налаштовуються лише конфігурацією. Через MCP доступні `select_sample`, `benchmark_catalogue` (≤ 5 × 10) і `batch_vehicle_audit` (≤ 20). Великі прогони виконуються CLI на хості adapter у межах тих самих лімітів (READ ONLY, тайм-аути, послідовно). Для 1 000 × 10 потрібна аналітична копія: оцінка ≈ 1 000 × 10 × 0,27 с ≈ 45 хв навантаження.

## 11. Інструкція підключення Claude Code (після розгортання, §14)

1. Власник в Auth0 (`dev-s0r50f266n8esy55`):
   - додає permission `catalogue:research` в API `https://carpot-catalogue-api`;
   - видає його своєму користувачу (`ALLOWED_SUB`);
   - дозволяє цей scope клієнту, через який підключається Claude.
2. Claude Code: `claude mcp add --transport http carpot-oracle-research https://<домен нового сервісу>/mcp`, потім `/mcp` → Authenticate (браузерний OAuth).
3. Перевірка:
   - `research_limits` має повернути `transaction_read_only: true` і порожній `write_capable_grants`;
   - `list_tables` → 60 таблиць;
   - `execute_readonly_sql` з `SELECT 1 FROM prd LIMIT 1`.

## 12. Інструкція використання (коротко)

- Структура: `database_overview` → `describe_table` / `list_indexes` → `find_columns(purpose="oem")`.
- SQL:
  - спершу `explain_sql`, потім `execute_readonly_sql` з `:параметрами`;
  - пагінація через `offset` / `next_offset`;
  - важкий план → `mode="deep"` (≤ 30 с, послідовно).
- Порівняння алгоритмів: `compare_queries` (поле `identical_results` показує, чи не втрачено дані).
- Каталог:
  - `vehicle_parts_catalogue` (сторінки по 300);
  - повністю — `export_catalogue` → `read_export` (фрагменти по 200 000 символів, зберігається 24 год).
- Якість: `analyze_duplicates`, `analyze_oem_conflicts`, `catalogue_coverage`, `compare_vehicles`.

## 13. Обмеження

- TecDoc 1Q2018 — статичний знімок 2018 року.
- OEM-зв'язки — це крос-референси TecAlliance, **не заводський EPC і не VIN-fitment** (`fitment_verified=false` у кожній відповіді).
- `article_li` фактично недоступна з боку авто без індексу.
- Повний скан таблиць понад 6 M рядків на робочій БД заборонено.
- `TABLE_ROWS` у відповідях завжди позначено як оцінку.
- Метрики процесу `mysqld` і диска datadir недоступні дослідницькому користувачу; позначаються `unavailable`.
- Статистика n = 15 має низьку потужність; p-значення пермутаційні (5 000 перестановок) або χ²-наближення.

## 14. Невиконані завдання та що потрібно від власника

> Історичний стан до погодження. Кроки MySQL, adapter, tailnet, Railway і Auth0 (з боку власника) **виконано** — див. §17. Відкритим залишився лише OAuth-вхід у Claude Code.

| Крок | Статус | Причина / дія |
|---|---|---|
| MySQL-користувач `carpot_research_ro` | **не виконано** | Класифікатор дозволів відхилив зміну на робочій VM. Скрипт: `catalogue/oracle_research/deploy/create_research_db_user.sh` (ідемпотентний, без виводу пароля). |
| Research adapter на VM (systemd, `:8082`, tailnet `:10000`) | **не виконано** | Потрібне погодження. `deploy/install_research_adapter.sh` + `carpot-oracle-research.service`. Чинний adapter `:8081` не зачіпається. |
| Новий Railway-сервіс `carpot-oracle-research-mcp` (`catalogue-staging`) | **не виконано** | Залежить від adapter. Конфігурація: repo `TsPa33/telegram-bot`, гілка цієї PR, `rootDirectory=/catalogue`, `dockerfilePath=research_mcp/Dockerfile`; змінні `CATALOGUE_API_KEY=${{catalogue-api.CATALOGUE_API_KEY}}`, `ALLOWED_SUB=${{carpot-catalogue-mcp.ALLOWED_SUB}}`, `RESEARCH_ADAPTER_URL=https://carpot-oracle.tailf95906.ts.net:10000`, `RESEARCH_ADAPTER_KEY` (= `ORACLE_RESEARCH_KEY` з VM), `ORACLE_HTTP_PROXY=http://carpot-oracle-relay.railway.internal:1055`. |
| Auth0 permission `catalogue:research` | **не виконано** | Немає доступу до Auth0. |
| Перевірка OAuth / MCP у Claude Code, реальний SQL «через MCP», MCP-час | **не виконано** | Залежить від трьох кроків вище. Перевірено еквівалентний шлях без MCP-шару: guard → plan → READ ONLY на живій БД + HTTP adapter (loopback). MCP-шар покрито тестами з підписаними RS256-токенами. |
| Ізольована тестова БД для доказу відсутності запису | **частково** | Ізольованої MySQL на цій машині немає. Доказ отримано на робочій БД безпечними спробами запису (неіснуюча таблиця, no-op UPDATE, тимчасова таблиця) — усі відхилено самим MySQL. |
| Інструменти engine/axle/trees/article_prd на живій БД | **частково** | Код перевірено, але чинний RO-користувач не має прав на ці таблиці (1142). Запрацюють із `carpot_research_ro`. |

## 15. Commit, PR, CI, розгортання

- Commits: `aea79947` (реалізація), наступний коміт гілки — сумісність тестів зі спільним CI та цей розділ.
- PR: **Draft #636** — https://github.com/TsPa33/telegram-bot/pull/636 (база `feature/carpot-oracle-live-graph-20261126`).
- CI першого прогону: `research-mcp (3.11)` і `(3.12)` — **pass** (тести + збірка Docker-образу MCP). Спільна перевірка «Catalogue read-only API and source contracts» впала на зборі тестів (немає `sqlglot`/`PyJWT` у `catalogue/requirements.txt`). Виправлено через `pytest.importorskip`; спільний workflow не змінювався.
- CI: `.github/workflows/carpot-oracle-research-mcp-2.yml` (Python 3.11 / 3.12, тести + збірка Docker-образу MCP).
- Deployment ID: `86e12ce7-cbb3-407f-a979-bb115acde66f` (Railway, `carpot-oracle-research-mcp`, commit `20843594`); adapter на VM — коміт `2f832ede` (див. §17).
- **Поточний стан (2026-12-12):** deployment `5efab379-a653-400f-94d3-21b34ffba20b` (MCP, commit `de989164`), adapter на VM — коміт `dbc160ea` (див. §18).

## 16. План rollback

- **Research adapter (VM):**
  - `sudo bash rollback_research_adapter.sh` — зупинка сервісу і зняття tailnet-порту 10000;
  - `--previous` — повернення попередньої версії коду з резервної копії, створеної інсталятором;
  - `--purge` — додатково `DROP USER carpot_research_ro` і видалення env.

  Чинний `carpot-oracle-adapter` (8081) не зачіпається, скрипт перевіряє його статус.
- **Research MCP (Railway):** окремий сервіс. Відкат — `redeploy` попереднього deployment або видалення сервісу. Чинний `carpot-catalogue-mcp` і конектор `CarPot Oracle Read Only` залишаються без змін.
- **Код:** PR не зливається без погодження. Гілка ізольована, `main` і робочі гілки не змінювались.


## 17. Розгортання та перевірка (2026-12-11, за погодженням власника)

### 17.1 Що розгорнуто

| Компонент | Факт |
|---|---|
| MySQL | `carpot_research_ro@127.0.0.1`: `USAGE` + `SELECT` на всі 60 таблиць td1q2018 + 4 таблиці performance_schema (разом 65 рядків `SHOW GRANTS`, жодного не-SELECT), `MAX_USER_CONNECTIONS 4`. Пароль і ключ adapter лише в `/etc/carpot/oracle-research.env` (0640 root:carpot-oracle-research). Режим `/etc/carpot` (700) не змінено. |
| Research adapter | `carpot-oracle-research.service`, `/opt/carpot/oracle-research`, 127.0.0.1:8082, Python 3.12 venv (`fastapi`, `uvicorn`, `PyMySQL`, `cryptography`, `sqlglot`). Tailnet: `tailscale serve --https=10000` → `https://carpot-oracle.tailf95906.ts.net:10000` (лише tailnet). Чинний adapter `:8081` працює далі тим самим процесом (PID не змінився). Резервні копії коду: `oracle_research.backup-20261211T200538Z`, `…T201343Z`. |
| Research MCP | Railway service `carpot-oracle-research-mcp` (`36db0515-6d2d-4144-ab93-7fc8ab06c058`), лише `catalogue-staging`, джерело `TsPa33/telegram-bot` / `feature/carpot-oracle-research-mcp-2.0`, **зафіксовано на commit `20843594`**, Dockerfile `catalogue/research_mcp/Dockerfile`, healthcheck `/health`. Deployment `86e12ce7-cbb3-407f-a979-bb115acde66f` — SUCCESS. |
| Змінні MCP | `CATALOGUE_API_KEY=${{catalogue-api.CATALOGUE_API_KEY}}`, `ALLOWED_SUB=${{carpot-catalogue-mcp.ALLOWED_SUB}}` (посилання, значення не читались), `RESEARCH_ADAPTER_URL`, `ORACLE_HTTP_PROXY=http://carpot-oracle-relay.railway.internal:1055`, `RESEARCH_ADAPTER_KEY` (передано конвеєром VM → `railway variable set --stdin`, без виводу). |

Виправлення, виявлені під час розгортання:
- **`20843594`:**
  - додано залежність `cryptography`, без якої PyMySQL не автентифікується через `caching_sha2_password`;
  - інсталятор більше не змінює режим `/etc/carpot`;
  - заголовок 401 рекламує `catalogue:read catalogue:research`;
  - у лог авторизації додано `azp`/`aud` (це публічні ID).
- **`2f832ede`:** plan gate хибно відхиляв `SELECT … FROM <велика таблиця> LIMIT n`, бо EXPLAIN показує `ALL` і вартість усієї таблиці. Тепер просте читання однієї таблиці без WHERE/ORDER/GROUP/JOIN/агрегатів із LIMIT ≤ 1000 позначається як early-exit і пропускається. Тайм-аути й ліміти рядків діють і далі. Додано 11 тестів, разом **206/206**.

### 17.2 Результати реального тестування

Тести виконано всередині контейнера MCP функціями сервера `research_call` і `legacy_call`. Це повний мережевий шлях Railway → relay → Tailscale → adapter → MySQL; не перевірявся лише шар OAuth, бо для нього потрібен браузерний вхід власника. Результати: `results/mcp_acceptance.json`.

| Перевірка | Результат |
|---|---|
| 39 research-інструментів (54 виклики + `read_export`) | **усі 39 інструментів ok**; 3 виклики — навмисні відмови (`large_table_scan` для `COUNT(*)` по 215 M, `forbidden_function` для `SLEEP`, `forbidden_schema` для `mysql.user`) |
| Доступ до 60 таблиць (`sample_table`, 1 рядок) | **60/60** |
| 11 legacy-інструментів через новий MCP | **11/11** (медіана 346 мс) |
| Двигуни / мости | `engine_parts_catalogue` 8260 (MB OM 446.932): 75 типів; `axle_parts_catalogue` 4396 (MB HT2/1S-3,7): 2 типи; `full_vehicle_catalogue` для 107555 і 8387 з компонентами |
| Дерева категорій | 19990: 501 вузол дерева, 368 вузлів PDS, 0 вузлів PDS поза деревом, 133 вузли дерева без запчастин; Atego 2 8406: 353 / 261 / 0 / 92 |
| Додаткові джерела | `trace_oem 272440` через `article_prd`: 3 типи запчастин (194 — 29 артикулів, 193 — 3, 195 — 1), тобто один OEM пов'язаний з кількома типами; Atego 2: 3 типи лише в article_links (1055, 1062, 1392) |
| Легкові / вантажні каталоги | 107555: 113 типів, 80 з OEM, 372 / 316 OEM; DAF 8387: 434 / 394; Atego 2 8406: 380 типів |
| Експорт | `export_catalogue` 107555: JSON 142 KB + CSV 73 KB з sha256; `read_export` читає фрагменти |
| Performance | `index_efficiency`: на `article_links` індекси `PRIMARY` і `supplierid` жодного разу не читалися від старту сервера, `linkageid` — 60 M читань. `slow_query_analysis`: найважчі digests — історичні INSERT імпорту 21–22.11 (`passanger_car_pds`, `article_cross`) |
| READ ONLY від `carpot_research_ro` | `INSERT` → 1142, `UPDATE … WHERE 1=0` → 1142, `CREATE TEMPORARY TABLE` → 1792; `@@transaction_read_only=1`; `write_capable_grants=[]` |
| OAuth (публічний URL) | без токена → 401 з `resource_metadata` і `scope="catalogue:read catalogue:research"`; підроблений токен → 401; metadata `/.well-known/oauth-protected-resource/mcp` коректна. Відмова без `catalogue:research` при валідному токені покрита тестом `test_research_requires_permission`; на живому сервісі її буде підтверджено після входу (§17.4). |

### 17.3 Час відповіді

| Шлях | Медіана |
|---|---|
| Adapter, сервер (типові інструменти) | 3–50 мс; каталог 19990 близько 300 мс |
| MCP-контейнер → relay → Tailscale → adapter → назад | **325 мс** (накладні витрати мережі медіана **308 мс**, min 294, max 608) |
| Legacy через новий MCP → catalogue-api → relay → adapter 0.4.4 | 346 мс |
| Повний виклик з Claude Code (OAuth + HTTPS до Railway + наведене вище) | буде виміряно після входу; поле `mcp_roundtrip_ms` повертається в кожній відповіді |

Близько 300 мс мережевих витрат дає relay: на ньому `TS_DEBUG_ALWAYS_USE_DERP`, тож трафік іде через DERP (iad), а кожен виклик відкриває нове TLS-з'єднання. Як оптимізацію (окреме рішення) можна розглянути повторне використання HTTP-з'єднання в MCP і прямий шлях Tailscale.

### 17.4 OAuth / Auth0 та підключення Claude Code

**Що перевірено.** Auth0 tenant `dev-s0r50f266n8esy55` **не має Dynamic Client Registration** (у discovery відсутній `registration_endpoint`). Тому Claude Code може використати лише заздалегідь зареєстрований клієнт. MCP приймає токен за таких умов:

| Клієнт (`azp`) | Обов'язковий `aud` | Інші вимоги |
|---|---|---|
| `syrts00AvYIfv5oWAvBTLufjLCeFh6cw` | `https://carpot-catalogue-api` — API, де ви вже створили `catalogue:research` | `sub == ALLOWED_SUB`; `scope` і `permissions` містять `catalogue:read` (для research-інструментів також `catalogue:research`) |
| `9ky8Dbzp7KcUxYyBrYMfnqvrMi2mXGEF` | `https://carpot-oracle-research-mcp-catalogue-staging.up.railway.app/mcp` (resource) | те саме |

**Підключено в Claude Code (user scope):** `carpot-oracle-research` → MCP URL.
- Спершу використовувався клієнт `syrts00…`: вхід «успішний», але токен порожній, бо цей клієнт конфіденційний.
- **Фактична робоча конфігурація (2026-12-12):** `--client-id 9ky8Dbzp7KcUxYyBrYMfnqvrMi2mXGEF --callback-port 8765`, підключено. Див. §18.

**Дії власника:**
1. Auth0 → Applications → застосунок `syrts00…`:
   - додати `http://localhost:8765/callback` в **Allowed Callback URLs**;
   - переконатися, що тип застосунку дозволяє PKCE без секрету (Native / SPA). Якщо це Regular Web App із секретом, виконати `claude mcp remove carpot-oracle-research -s user`, потім `claude mcp add --transport http -s user --client-id syrts00AvYIfv5oWAvBTLufjLCeFh6cw --client-secret --callback-port 8765 carpot-oracle-research https://carpot-oracle-research-mcp-catalogue-staging.up.railway.app/mcp` і ввести секрет у запиті.
2. Auth0 → APIs → `https://carpot-catalogue-api` → Machine to Machine / User access: дозволити цьому застосунку доступ користувача з permissions `catalogue:read`, `catalogue:research`.
3. Якщо Auth0 у tenant перетворює параметр `resource` на audience (Resource Parameter Compatibility Profile), створити ще й API з identifier `https://carpot-oracle-research-mcp-catalogue-staging.up.railway.app/mcp`: RBAC ON, Add Permissions in the Access Token ON, permissions `catalogue:read` і `catalogue:research` призначити своєму користувачу, авторизувати застосунок.

   Ознака, що це потрібно: Auth0 повертає «Service not found». Перевірити можна в логах Railway сервісу: подія `mcp_authz` з полями `azp`, `aud`, `research`.
4. У Claude Code: `/mcp` → `carpot-oracle-research` → Authenticate. Перевірка:
   - `research_limits` має повернути `carpot_research_ro`, `transaction_read_only=true`;
   - `execute_readonly_sql` із `SELECT COUNT(*) FROM prd` (або `explain_sql`).

Альтернатива: додати кастомний конектор у claude.ai (Settings → Connectors) з тим самим URL і тим самим OAuth client ID, що в «CarPot Oracle Read Only». Він автоматично з'явиться і в Claude Code.

### 17.5 Rollback

- **MCP:** видалити Railway-сервіс `carpot-oracle-research-mcp` або виконати redeploy попереднього deployment. Чинний конектор від цього не залежить.
- **Adapter:**
  - `sudo bash /opt/carpot/oracle-research/oracle_research/deploy/rollback_research_adapter.sh` — зупинка і зняття `:10000`;
  - `--previous` — відкат коду;
  - `--purge` — додатково `DROP USER carpot_research_ro`.
- **Claude Code:** `claude mcp remove carpot-oracle-research -s user`.

### 17.6 Невирішене

1. ~~OAuth-вхід і MCP-виклики з Claude Code~~ — виконано 2026-12-12 (§18). Відкритою лишилася жива перевірка відмови з токеном без `catalogue:research` (§18.4).
2. Мережева затримка близько 300 мс на виклик через DERP-relay (оптимізація — окреме рішення).
3. `article_li` без індексу за `linkageId`: потрібна аналітична копія.
4. Повні каталоги TecDoc не комітяться до погодження прав.


## 18. Фінальне приймальне тестування через MCP-підключення Claude Code (2026-12-12)

Усі виклики йшли через інструменти `mcp__carpot-oracle-research__*` у Claude Code з OAuth-токеном. SSH, прямий MySQL і HTTP adapter як заміну MCP не використовували; SSH застосовувався лише для встановлення виправлення adapter (§18.3). Сирі результати: `results/claude_code_acceptance.json`.

### 18.1 Підключення OAuth

| Крок | Факт |
|---|---|
| Причина першого невдалого входу | Клієнт `syrts00…` конфіденційний: обмін коду на токен без секрету → `access_denied: Unauthorized`; Claude Code зберіг порожній токен. Перевірено запитом до `/oauth/token` з недійсним кодом (`9ky8…` → `invalid_grant`, тобто публічний PKCE-клієнт). |
| Що змінено | Лише локальний запис Claude Code: клієнт `9ky8…` (callback 8765). Власник в Auth0 додав `http://localhost:8765/callback` і User-delegated Access з обома дозволами для API нового MCP. Сервер MCP не змінювався, перевірки не послаблено. |
| Токен на сервері (лог `mcp_authz`) | `azp=9ky8Dbzp7KcUxYyBrYMfnqvrMi2mXGEF`, `aud=https://carpot-oracle-research-mcp-catalogue-staging.up.railway.app/mcp`; `subject`, `client`, `scope`, `permission`, `permission_claim_present`, `research` — усі `true` |
| Без токена / з недійсним токеном | 401 / 401 |

### 18.2 Результати 12 перевірок

| # | Перевірка | Результат |
|---|---|---|
| 1 | Доступність інструментів | **50/50** (11 legacy + 39 research) у списку Claude Code; **кожен із 50 викликано**, усі повернули дані |
| 2 | 60 таблиць | **60/60** (`sample_table`, 1 рядок кожна) |
| 3 | `research_limits`, READ ONLY | `carpot_research_ro@127.0.0.1`, `transaction_read_only=true`, 64 SELECT-гранти + USAGE, `write_capable_grants=[]`; ліміти 5 с / 30 с, 1000 рядків, 120 викл./хв |
| 4 | Реальні SELECT | JOIN `passanger_cars`×`models`×`passanger_car_pds` + GROUP BY: 19990 = 355, 107555 = 113, 126478 = 63 типи (SQL 20 мс). Відмови сервера: `SLEEP` → `forbidden_function`; `mysql.user` → `forbidden_schema`; GROUP BY по `article_links` (215 M, deep) → `large_table_scan`; `FOR UPDATE` → `forbidden_construct`; `INTO OUTFILE` → `parse_failed`. `DELETE` до сервера не дійшов: його заблокував класифікатор дозволів Claude Code на боці клієнта. Обхід не застосовувався; серверна відмова доведена тестами guard і доказом запису від 11.12 (1142/1792) |
| 5 | EXPLAIN / Benchmark | `explain_sql analyze`: covering index lookup `passangercarid`, 7 155 рядків, 4,5 мс. `benchmark_sql` ×10: медіана 4,98 мс, CV 4,6 %, результат стабільний. `compare_queries` DISTINCT vs GROUP BY: результати ідентичні, різниця 0,4 % |
| 6 | Категорії, запчастини, OEM | XC90 I 19990: 45 категорій, 355 типів, 270 з OEM, 2 589 / 1 882 OEM, 3 144 пари (збігається з бенчмарком). `trace_oem 30681216` → VOLVO, тип 4113. Legacy `vehicle_oem`, `vehicle_prd`, `oem_by_number`, `oem_by_article` працюють |
| 7 | Зв'язки таблиць | `find_relations`, `trace_vehicle` (DAF 8387: двигун 18903, мости 5777/5774/5789, кабіни 1693/1694), `compare_data_sources` 107555 (PDS = links, Jaccard 1,0), `analyze_linkage_types` (7 типів), `trace_product 82` на мосту 4396 |
| 8 | Двигуни та мости | Двигун 8260 (MB OM 446.932): 75 типів, 71 з OEM. Міст 4396 (HT2/1S-3,7): 2 типи, 23 OEM. `full_vehicle_catalogue` Atego 2: двигуни OM 900/904 (66–79 типів), мости (5–6 типів) |
| 9 | Експорт JSON/CSV | 107555: JSON 167 KB + CSV 73 KB; DAF 8387 з компонентами: JSON 1,1 MB (6 фрагментів) + CSV 689 KB (3 фрагменти). **Знайдено дефект**, див. §18.3 |
| 10 | Повний час MCP | §18.3 |
| 11 | OAuth audience / scopes / permissions | §18.1: усі перевірки `true` |
| 12 | Відмова без `catalogue:research` | **Наживо не виконано**: для цього потрібен токен без дозволу. Сервер перевіряє прапорець `research` на кожному запиті (поле в лозі), а `test_research_requires_permission` доводить відмову для токена лише з `catalogue:read` і для токена зі scope без permission; adapter при цьому не викликається. Процедура для власника — §18.4 |

### 18.3 Знайдені дефекти та виправлення

| Дефект | Причина | Виправлення | Перевірка |
|---|---|---|---|
| `read_export` CSV: маніфест 55 455 символів, отримано 55 012 | файл читався з перетворенням нових рядків, `\r\n` → `\n`; вміст не збігався з sha256 маніфесту | `dbc160ea`: `open(..., newline="")`; тест звіряє кількість символів і sha256 для JSON та CSV | adapter перевстановлено (резервна копія `backup-20261212T112926Z`, 8081 той самий PID 314450, `/etc/carpot` 700); через MCP повернуто 55 455 символів, `\r\n` збережено |
| Паралельні MCP-виклики виконувались послідовно: тривалість на сервері 330, 640, 950 … 6 200 мс для ~20 викликів | `authorize`, `legacy_call`, `research_call` (httpx, JWKS) — блокувальні виклики в async-обробнику, тож цикл подій чекав на кожен | `de989164`: `run_in_threadpool`; adapter і далі обмежує навантаження (3 звичайні, важкі послідовно). Тест на 4 паралельні виклики падає на старому коді й проходить на новому | Railway deployment `5efab379` SUCCESS; 8 паралельних викликів: **363–457 мс** кожен (прогрітий сервіс), 1,8–2,5 с для першого пакета після розгортання (JWKS + нові з'єднання) |

Тести: **207/207**.

**Повний час відповіді MCP (тест 10):**

| Шлях | Значення |
|---|---|
| Одиночний виклик, на сервері Railway (`/mcp`, повна обробка) | 321–409 мс |
| `mcp_roundtrip_ms` (MCP → relay → adapter → MCP), типові інструменти | 297–335 мс |
| Робота adapter + MySQL, типові інструменти | 2,6–5 мс |
| Каталог XC90 I 19990 (`vehicle_parts_catalogue`) | adapter 313 мс, MCP 617 мс |
| `batch_vehicle_audit` (5 авто) | 1,08 с |

Понад 95 % часу простого виклику припадає на мережевий шлях через DERP-relay, а не на БД.

### 18.4 Що лишилось

1. **Жива відмова без `catalogue:research`.** Процедура для власника:
   1. Auth0 → User Management → свій користувач → Permissions → тимчасово прибрати `catalogue:research` для API нового MCP.
   2. У Claude Code: `/mcp` → `carpot-oracle-research` → Re-authenticate.
   3. Викликати `research_limits`: очікується `Forbidden: the research tools require the OAuth permission catalogue:research`. Legacy-інструменти (наприклад, `search_manufacturers`) мають працювати.
   4. Повернути дозвіл і повторно увійти.
2. Затримка близько 300 мс на виклик через DERP-relay (окреме рішення).
3. `article_li` без індексу за `linkageId`.
4. Права на повні каталоги TecDoc.
