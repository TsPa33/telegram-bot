# CP-01.1 — Аудит чинної системи обробки запчастин

Гілка аудиту: `feature/carpot-data-studio` @ `e61a4aa5` (контрольний commit пакета UI/UX). Усі шляхи — від `warehouse/backend/`, якщо не вказано інше.

## 1. Карта механізмів

| Питання | Де реалізовано | Як працює | Оцінка |
|---|---|---|---|
| Нормалізація назв | `app/services/canonical_rules.py` → `norm()`, `surface()`; `canonical_terms.py` → `extract_terms()` | NFKC + casefold; прибирає напрями (лів/прав/перед/зад/верх/низ/внутр/зовн), колір, косметику, модель/марку, роки, OEM, коди двигунів; повертає `phrase` + `features` + `conflicts` | Якісна основа, **перевикористано** в 2.0. Обмеження: напрями видаляються з фрази, тому «двері передні/задні» не розрізняються на рівні типу (лише через `installation`). |
| Класифікація Aleto | `app/services/aleto_evidence.py` → `offer_types()` = `shared_types()` (спільні правила по кожному розділу оголошення), інакше `market_type()` → `market_classifier.classify_offer()` | Точна повна фраза → функціональний префікс → переглянуті аліаси `market_title_aliases_v1.tsv` | Це **старий алгоритм** у benchmark. Помилки: префікс/аліас без контексту («… дверей багажника» → двері; «насос оливний АКПП» → масляний насос двигуна; «датчик температури у пічці» → зовнішньої температури). |
| Канонічні типи | `canonical_rules.TYPES` (869), збирається з `canonical_rules_v1_5.json`, `canonical_universal_v2c.json`, `canonical_synonyms_v1.json`, `master_parts_seed_v02.tsv` (166 Master), `plan_parts_catalogue_uk_v1.tsv` | Детермінований `uuid5` від (категорія, підкатегорія, назва); `MASTER_TYPES` (166), `PRD_TYPES` (151 PRD → тип), `CATALOGUE_TYPES` | Перевикористано як словник 2.0. **Знайдено ≥47 груп дублікатів** (`Кермова рейка`/`Рейка рульового механізму`/`Рульовий механізм`/`Кермовий механізм`, `Сажевий`/`Сажовий фільтр`, …) — винесено в `data/recognition/type_equivalents_v1.tsv` і пропозиції `merge_duplicates`. |
| OEM | (а) `data_engine.normalize_oem()`; (б) `canonical_rules.variant()` (OEM як непрозорий рядок); (в) `volvo_oem_review.normalized()` (NFKC+casefold+пробіли); (г) `auto_oem.py` (зв'язки з Oracle) | (а) прибирає пробіли/крапки/дефіси, відділяє суфікси, **знімає провідні нулі, якщо лишається ≥6 цифр** | (а) — ризик злиття різних номерів (`0123456` і `123456`); немає простору ідентифікаторів марки. 2.0 має власний консервативний `recognition/oem.py` (нулі зберігаються, ключ = `марка:код`). |
| Зв'язки з Oracle | `auto_oem.py` (`SourceCache`, `ORACLE_LOOKUP_LIMIT=24`, лише staging і `WAREHOUSE_ORACLE_OEM_ENABLED=true`); `catalogue/app.py` (MySQL `pymysql`, read-only) | OEM-посилання як «cross-reference defaults», не підтверджений OE | Обережно і правильно. В експортах `oracle-graph-*.json` у статті немає марки OEM: список OEM aftermarket-статті містить номери **інших марок** — без перевірки формату марки виникають хибні збіги (див. CP01_DATA_SOURCES_AUDIT §2). |
| Зв'язки з Master | `master_catalogue_runtime.py` (`MasterCatalogueBinding`, staging), `canonical_rules.MASTER_TYPES/PRD_TYPES` | PRD → Master-тип | Перевикористано (`PRD_TYPES` у `catalogue_index`). |
| Ціни | `aleto_prices` (робочий простір), `market_evidence_offers.price_uah` (глобально), `price_engine/`, `shared_price_references`, `price_decisions` | Ціни розділені за станом (б/в, з дефектом, новий оригінал, аналог) | Recognition Engine ціни **лише зберігає** у вихідному рядку, не змінює. |
| Сумісність | `data_engine.annotate_oem()` (`fitment`: modification для Oracle, generation для ринку), `aleto_evidence.select_additions()` (роки, двигун, привід), `catalogue_contract.contradicted()` | Ринок ніколи не підтверджує модифікацію | Правильний принцип; 2.0 переносить його в окремий вимір `compatibility` (рівні none/generation/modification). |
| Каталоги авто | `data_engine.build_catalogue()` → контракт `carpot.catalogue.contract.v1`; `constructive_catalogue.py` (`refine`); `market_evidence.compare()` | Oracle + Plan.parts + Aleto (кандидати `market_status=candidate`) | Не змінювався. |
| Конфлікти | `data_engine.annotate_oem` (`cross_type_conflict`), `canonical_rules.classify` (`review`: «Function/context disagreement», «Installation is missing or contradictory») | Конфлікт → review | Перевикористано; 2.0 додає конструктивні заборони (guards) та колективні розбіжності. |
| Дедуплікація | `data_studio/evidence.py` (один рядок на статтю каталогу, останнє спостереження), `data_engine.merge_oem()` | | Перевикористано як адаптер; 2.0 додає незалежність описів (копії однієї назви = один голос). |

## 2. Наявні модулі з переліку пакета

| Модуль | Стан | Використання в 2.0 |
|---|---|---|
| `market_classifier` | є, `carpot.market-classifier.v1` | кандидат «market_classifier», найслабше джерело, проходить guards |
| `market_evidence` | є (сервіс + модель, міграція `d20261206001`) | адаптер `adapters.market_evidence_page()` |
| `aleto_evidence` | є, `carpot.aleto-evidence.v2` | старий алгоритм (benchmark), `shared_types`, `market_type`, `model_line` |
| `aleto_adapter` | є (пакет Aleto робочого простору) | не потрібен: працюємо з глобальною таблицею |
| `data_engine` | є, `carpot.data-engine.v1.1` | не змінено; `normalize_oem` свідомо не використано |
| `auto_oem` | є | не змінено |
| `vehicle_source`, `vehicle_source_partsbond` | є (пакети VIN/PartsBond у Warehouse) | не змінено; PartsBond для 2.0 — лише збережений архів EPC |
| локальний парсер Aleto | `data_studio/evidence.py`, `data_studio/aleto_worker.py` | логіку збирача відтворено в `adapters.aleto_sqlite_offers()` (read-only) |
| Master Catalogue | `master_parts_seed_v02.tsv`, `master_catalogue_runtime.py`, `canonical_*` | словник типів 2.0 |

## 3. Що спричиняє хибні зіставлення (виміряно)

На еталоні (`docs/cp01/CP01_BENCHMARK_REPORT.md`) старий алгоритм робить 18 хибних прийнять з 300 (3,6% вибірки). Класи:

1. Контекст кришки багажника: «Петля / Замок / Обшивка / Скло **дверей багажника**» → тип бокових дверей (`market_classifier` префікс).
2. Голова-компонент: «Обшивка арки» → Підкрилок; «Поріг (пластик)» → Поріг кузова; «Пружина скоби супорта» → Пружина підвіски.
3. Контекст агрегату: «Насос оливний АКПП» → Масляний насос (двигуна), «Піддон оливний АКПП» → Масляний піддон.
4. Відмінкова форма «у пічці» не збігається з «пічк» → «Датчик температури у пічці» → Датчик зовнішньої температури.
5. Електропривід кришки багажника → газовий упор.

Окремо: `data_engine.normalize_oem` знімає провідні нулі; Oracle-експорти без марки OEM.

## 4. Рішення: що вдосконалено, що створено

- **Не дубльовано**: нормалізатор (`surface`), класифікатори (`classify`, `classify_offer`), словник типів, збирач пропозицій — усе викликається з 2.0.
- **Створено поверх**: функціональний словник із контекстом, конструктивні заборони, консервативний OEM Resolver, колективний аналіз, багатовимірні статуси, сховище й API для CRM.
- **Не змінено**: Warehouse, план розбору, VIN, Billing, ціни, `data_engine`, `auto_oem`, каталоги авто.
