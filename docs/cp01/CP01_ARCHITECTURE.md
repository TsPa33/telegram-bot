# CP-01.3 — Архітектура CarPot Part Recognition Engine 2.0

Один Python-пакет у Warehouse backend (`warehouse/backend/app/recognition/`), без нових мікросервісів: рушій — чиста бібліотека; сховище й API — у наявному застосунку Warehouse (та сама БД, авторизація, журнали); масова обробка — CLI або фоновий потік з обмеженими кроками. Окремий сервіс виправданий лише тоді, коли обробка вийде за межі одного процесу (див. «Масштабування»).

## 1. Компоненти → файли

| Компонент пакета | Реалізація |
|---|---|
| 1 Input Normalizer | `normalize.py` (`fold`, `tokens`, `phrase_key`) + наявний `canonical_rules.surface` |
| 2 OEM Resolver | `oem.py` (`parse`, `code_of`, `scope_of`, `FORMATS`, `AFTERMARKET`, `relation`) |
| 3 Article Resolver | `oem.py` (`aftermarket_article_format`) + `catalogue_index.py` (статті Oracle) |
| 4 Candidate Generator | `engine._candidates` — shared rules, lexicon, market classifier, fuzzy (опційно) |
| 5 Semantic Recognition | `lexicon.py` + `data/recognition/lexicon_v1.txt` (420 рядків, UA/RU/EN основи) |
| 6 Category Resolver | наявні `canonical_rules.classify` з розділами оголошення (`paths`) |
| 7 Attribute Extractor | `attributes.py` |
| 8 Compatibility Validator | `engine._compatibility` (рівні none / generation / modification) |
| 9 Cross-reference Resolver | `oem.relation` (спрямовані зв'язки, `identity=False`) |
| 10 Evidence Engine | `engine.recognise_offer` → `evidence{tokens, candidates, negative, rejected, collective, catalogue}` |
| 11 Confidence Engine | `engine._decide_type`, `_oem_status`, `_attribute_status`, `_compatibility`, `_master_mapping`, `_kit_check` |
| 12 Conflict Detector | `guards.py` (context / head / function) + колективні розбіжності |
| 13 Canonical Mapping | `equivalents.py`, `changes.py` (пропозиції, пакети, overlay) |
| 14 Recognition Cache | `recognition_results` (ключ `source+catalogue+source_id+version_key`, `input_sha`): повтор тієї ж версії нічого не перераховує в БД |
| 15 Feedback Engine | `recognition_decisions` (лише human/catalogue), API `/decisions` |
| 16 Processing Job Manager | `jobs.py` |
| 17 Analytics Engine | `analytics.py` |
| 18 Audit Engine | `audit.py` + `recognition_audit_events` (append-only тригер) |
| Image Engine (майбутній) | `images.py` (інтерфейс, без CV) |
| Адаптери джерел | `adapters.py` (market_evidence, aleto_sqlite, gold) |

## 2. Потік даних

```
джерело (адаптер) ─► offer{source, catalogue, article, title, oem, paths, ...}
     │
     ▼
RecognitionEngine.recognise_offer
     ├─ tokens / attributes / OEM entries
     ├─ candidates: shared_rules ─┐
     │              lexicon ─────┼─► guards ─► decide(type) ─► kit check
     │              market ──────┤                 ▲
     │              fuzzy ───────┘                 │
     ├─ collective(OEM, без себе і копій) ─────────┤
     └─ catalogue(brand-scoped OEM) ───────────────┘
     ▼
result{type, oem, attributes, compatibility, master, images, evidence, versions}
     │
     ├─ CLI ─► файли (CSV/JSONL/summary)            (ізольовано, dry-run)
     └─ JobManager ─► recognition_results ─► proposals ─► batch(diff) ─► approve ─► apply(overlay) ─► rollback
                                     └────────────► audit (кожна дія)
```

Aleto — один адаптер; рушій не має гілок під конкретне джерело.

## 3. Незалежність вимірів

Кожен результат має 5 окремих статусів (`VERIFIED / HIGH_CONFIDENCE / CANDIDATE / AMBIGUOUS / CONFLICT / UNRESOLVED / REJECTED`): тип, OEM, атрибути, сумісність, зв'язок з Master. Числового «загального confidence» немає; пороги — це правила-лічильники (наприклад, `COLLECTIVE_MIN_INDEPENDENT = 3`), а не ймовірності.

## 4. Версіонування

`result.versions` = engine (`carpot.recognition.engine.2.0.1`), lexicon (версія + sha256 тексту), shared_rules (`RULE_FINGERPRINT`), market_classifier, attributes, oem, guards, equivalents sha256. `version_key` = sha256 усіх версій (16 символів) — частина ключа результату, тому результати різних версій співіснують і порівнюються.

## 5. Ресурси й безпека виконання

- Один процес, один потік-воркер (вимкнений за замовчуванням: `WAREHOUSE_RECOGNITION_WORKER_ENABLED=true` лише на staging), кроки по `WAREHOUSE_RECOGNITION_BATCH=200`, пауза між кроками `WAREHOUSE_RECOGNITION_STEP_PAUSE=0.5` с (backpressure), `MAX_ATTEMPTS=3`.
- Масова обробка — CLI на копії даних; виміряно ~250–270 записів/с на одне ядро, ~170 МБ RSS на 10 тис. (CP01_BENCHMARK_REPORT §5).
- Жоден режим не пише в каталоги, склад, ціни, Billing. Застосування — лише в `recognition_catalogue_overlay` після затвердження пакета.

## 6. Масштабування (рішення на майбутнє)

Якщо потрібна паралельність: N процесів CLI по діапазонах `(catalogue, article)` з окремими контрольними точками (ключі результатів уже ідемпотентні). Для Debian (5 ядер) — не більше 2–3 процесів, щоб не заважати MySQL і завантаженню фото. Окремий сервіс не створено — немає технічної потреби.
