# Data Studio Stage 2: Catalogue Intelligence & CRM — report

Branch `feature/carpot-data-studio`, commits `63cfe622`, `b326f42d` and the commit with this report (model-line fix, §6). Staging only; production unchanged.
Audit before the change: `docs/audit/XC60II_CATALOGUE_AUDIT.md` (`1c4f1356`).

## 1. What was built

| Layer | Change |
|---|---|
| 3, classifier | `market_classifier.py` + `data/market_title_aliases_v1.tsv`. Universal: (1) the shared rules, (2) the longest beginning of the title the shared rules read as one function ("functional prefix"), (3) reviewed Ukrainian/Russian beginnings mapped to existing Master types. No make or model word in the table (tested). A beginning naming several functions (`накладка`, `блок керування`, `камера виду`, `датчик рівня`, a front `чверть`, `стартер-генератор`, `ключ балонний`) is left out or blocked with `-`. The place (side/axle) stated in the title is kept; contradicting words leave it unknown. |
| 3, evidence | `aleto_evidence` v2 uses the classifier only where the shared rules find nothing. Master types outside the vehicle catalogue proven by ≥2 original offers with an OEM, matching years and no contradicting powertrain become **market candidates**: added to the catalogue / dismantling plan with `market_status="candidate"`, `unverified=true`, label "Кандидат із ринкових оголошень…". Reviewed outside types keep the previous rule. Never added to stock. |
| 3, OEM | An OEM from offers stays market evidence (`aleto` source, flags) and is never confirmed for a modification by its presence alone. |
| 3→4 contract | Backward compatible: one optional key `market_status` on candidate types only. Existing types and hashes of vehicles without market evidence are unchanged. |
| Debian agent | `data_studio/evidence.py`: per source catalogue (parser `parts` + `crawl_offers`/`crawl_observations` + release supplement) one batch of normalised offers (article, title, OEM as written, condition, price, time, all listing sections), sent once per change, in parts ≤400 KB. A catalogue being parsed waits for the end of its run. Runs after every hourly measurement and on the CRM command `evidence.send`: new parsing results are processed automatically. |
| Queue P0–P4 | P0 point price requests (Price Worker, outside the catalogue queue). P1 client catalogues already collected: their evidence goes first. P2 (priority 40) client catalogues never or incompletely collected. P3 (priority 20) client catalogues older than 30 days: refresh. P4 (0) everything else, in directory (alphabetical) order. One catalogue = one row; nothing starts the queue. |
| Hub | `studio_evidence` (parts, cursor), `studio_demand` (make, model, year, count), Warehouse reports/commands with its client token. |
| Warehouse | Migration `d20261206001`: global `market_evidence_batches`, `market_evidence_offers`, `market_evidence_cursor` (no account, no personal data). Worker every 5 min: sends demand, reads parts after the cursor, applies complete batches (withdrawn offers removed, older batches marked replaced), reports to the hub. `saved_aleto` reads the account package **and** the shared table by model line + years. |
| Generations | `model_key` (shared table) and `aleto_evidence.model_line` (title check): `"XC60 II (246)" == "XC60"`; the generation is told apart by the source catalogue years (XC60 2009–2017 vs 2018–2026). A vehicle without a year and a model with several catalogues gets nothing rather than a guess. |
| Catalogue update | New market evidence changes the source token, so the next preparation rebuilds the catalogue. `POST /api/v1/vehicles/{id}/market-catalogue-refresh` rebuilds a pinned constructive catalogue through `refine`: touched rows stay as they are, untouched rows follow, new positions go to the dismantling plan, nothing is deleted, the previous version stays in `previous`; a repeat without new evidence changes nothing. |
| Prices | The comparison reports prices per condition (б/в, б/в з дефектом, новий оригінал, новий аналог), never one median of mixed states. The Price Engine already never mixes conditions. |
| CRM | Data Studio section reworked: summary tiles; tabs Огляд / Черга (filter by make/model and state, P-tier and reason per row) / Авто клієнтів / Результати (Aleto vs CarPot, new positions, new OEM, prices by condition) / Пакети (prepare, check, apply) / Динаміка / Інформаційна база / Сервер / Історія. Every button issues a real hub command. |

## 2. Classifier coverage (all 48 collected catalogues, read-only on Debian)

Offers are counted per catalogue (an offer listed in two catalogues counts twice).

| Make | Offers | Shared rules before | After (rules + classifier) |
|---|---:|---:|---:|
| Acura | 5 609 | 207 (3.7 %) | 2 656 (47.4 %) |
| Alfa Romeo | 1 003 | 0 | 511 (50.9 %) |
| Audi | 74 819 | 569 (0.8 %) | 36 891 (49.3 %) |
| Volvo | 24 006 | 4 078 (17.0 %) | 13 201 (55.0 %) |
| **All** | **105 437** | **4 854 (4.6 %)** | **53 259 (50.5 %)** |

Measured with `63cfe622`; `b326f42d` adds 47 further universal beginnings (XC60 II by title alone: 2 771 → 2 929).

## 3. VOLVO XC60 II (catalogue `volvo-xc60-2018-2023`, donor 49): before / after

| | Before (audit) | After |
|---|---:|---:|
| Offers reaching the vehicle catalogue | 0 (account tables empty, exact model `XC60 II (246)` ≠ `XC60`) | 5 124 (all; shared table, model line + years) |
| Offers with a recognised function | 871 | 2 933 on staging (`b326f42d` rules) |
| Distinct functions recognised | 100 | 191 |
| Catalogue types (214) with market offers | 0 used | 67 |
| New OEM codes for those types (market evidence, unconfirmed) | 0 | 371 |
| Positions proposed for the dismantling plan | 0 | 54 on staging (`57acd969`): 20 reviewed outside types + 34 market candidates (51 on Debian with `63cfe622`) |
| Remaining not recognised | 4 253 | 2 191 |

Market candidates include functions the donor catalogue lacks entirely: Капот, Амортизатор, Важіль підвіски, Пружина підвіски, Пневмоподушка, Радіатор охолодження, Турбокомпресор, Протитуманна фара, Решітка радіатора, Датчик паркування, Привід колеса… (full list: `GET /api/v1/vehicles/{id}/market-comparison`). The donor catalogue is sparse because its modification is `partial` (see §4).

Below MIN_OFFERS or without a review (31 `insufficient_evidence`, 42 `hold`) nothing is added.

## 4. "2.0 T8 Hybrid AWD" in the UI vs "B4204T (MHEV)" in the card

Read-only (`docs/audit/scripts/xc60_engine_identity_audit.py`, staging, no VIN printed):

- 2026-12-04 13:20:53 `vehicle_create`: engine `B4204T (MHEV)`, petrol, AWD, 2022. The VIN provider identity is **"B5 Mild-Hybrid AWD"** (source modification 139263).
- 13:22:49 `catalogue_contract_refine` with a selected modification: **"2.0 T8 Hybrid AWD"** (126482: 235 kW, petrol/electric, engine code B 4204 T35, readiness `partial`). The refinement accepts a selection while the vehicle has no identity yet; `carry_characteristics` did not overwrite the engine field.
- The UI shows `oracle_vehicle_identity.modification` (T8); the card shows the engine field (MHEV). Two independent facts (VIN provider + engine at intake) point to B5 MHEV; only the manual selection points to T8. `catalogue_contract.contradicted()` already treats the chosen modification as unproven, so its OEM numbers are not confirmed.
- **Nothing was changed.** The owner should check the engine plate / VIN. If it is B5 MHEV, choosing modification 139263 needs a "change modification" action (today `refine` refuses once an identity exists); proposal for Codex: the picker warns when the selected modification is not among the VIN provider identities.

## 5. Tests

| Suite | Result |
|---|---|
| Data Engine (`test_data_engine.py`, no DB) | 40 passed |
| Market classifier (`test_market_classifier.py`) | 10 passed (7 makes, UA/RU) |
| Market evidence (`test_market_evidence.py`, PostgreSQL `*_test`, migration) | 3 passed |
| Related Warehouse suites (contract, constructive ×5, Aleto, Price Engine, price lookup, coverage) | 289 passed; 1 failure only on Windows (`pwd` module, Linux-only startup test) |
| Price Engine + hub (SQLite and PostgreSQL) | 67 / 54+15 passed |
| Debian agent evidence (`data_studio/tests/test_evidence.py`) | 3 passed (+4 existing, 6 need a DB snapshot) |
| CRM Data Studio proxy | 6 passed |
| Frontend `tsc -b` | clean |

## 6. Deploy (staging)

- Staging DB backup before the migration: `/backup/pre-stage2-market-evidence-20261205.dump` (185 MB, `pg_restore -l` checked) on the volume of `warehouse-backup-a39ecfb6` (Railway volume snapshots are not available on this plan).
- `carpot-price-queue`, `carpot-control-preview`: deployed from `b326f42d` on push.
- `telegram-bot` (Warehouse API, migration on start): source pinned to `b326f42d` in warehouse-staging only.
- Debian: release `src-b326f42d` (+ `tools/local-aleto`), `current` switched; agent and Price Worker restarted. Rollback: `ln -sfn releases/src-742aadb8 /opt/carpot/app/current` and restart.
- Verified on staging (read-only): migration `d20261205001 -> d20261206001` applied; the first Warehouse sync applied **48 batches / 105 437 offers** (1:1 with Debian); cursor saved. After the fix below, donor 49 comparison: 54 proposed positions (34 market candidates + 20 reviewed). Donor 49 comparison: 5 124 offers, 5 102 with OEM, 2 933 recognised, 67 of 214 catalogue types with offers, 371 new OEM codes (unconfirmed), prices split by condition (e.g. Важіль підвіски: б/в median 3 058, б/в з дефектом 2 662, новий оригінал 8 329, новий аналог 3 686 UAH).
- Found on staging and fixed: the comparison proposed **0** new positions, because the title check compared the card model `XC60 II (246)` with the title model `xc60`. `select_additions` and `collect` now reduce the model to its line (`model_line`: `XC60 II (246)` → `xc60`, `A6 (C7)` → `a6`, `Golf VII` → `golf`); generations stay apart by years. Test added. A stale data-engine test assertion (every outside function reviewed) was narrowed to "an unreviewed function is only held, never added", since the classifier now recognises more functions.
- Not done by design: mass parsing, paid PartsBond, production, stock/reserves/sales, Agent Bridge.
