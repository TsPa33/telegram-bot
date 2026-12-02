# CarPot 1.0 — Data Engine checkpoint

Base: `1e38e0e48397111dfdbced9540a54784b9b6350b` (PR #605). Production, stock data, prices, Codex design: untouched. Nothing deployed.

Commits on `fix/master-catalogue-stabilization` (after the base): `75ef636` curated catalogue data and loader, `d8f6be0` vocabulary registration, `6bb0756` synonyms restored to base, `fe00dc3` engine, `cc704fd` tests, `12b094e` + `dbcde48` control-vehicle fixtures. Every pushed code/data file was compared byte-for-byte with the verified local copy.

## Architecture (no second catalogue)

| Level | Component | Code |
|---|---|---|
| 1 sources | Oracle export, Plan.parts `categories?ktype=`, Aleto accumulated data | read-only inputs |
| 2 adapters | `plan_parts_adapter`, `oracle_adapter` (+ packaged navigation fallback), `aleto_adapter` (OEM evidence only) | `app/services/data_engine.py` |
| 3 Master Catalogue | one constructive type per function: PRD seed → curated vocabulary → shared classifier → existing type by name → new deterministic type | `canonical_rules.py`, `plan_parts_catalogue.py`, `data/plan_parts_catalogue_uk_v1.tsv` |
| 4 Warehouse | consumes contract only; never re-normalises names, never depends on prices | Codex |

Plan.parts `pt_id` and Oracle PRD share one id space. The curated vocabulary (Ukrainian names, CarPot section/subcategory, kind) registers into the existing classifier (`CATALOGUE_TYPES`), so market titles and source types resolve to the same type ids. Regression on 22 740 market titles: 0 lost, 0 changed, 0 gained.

## Rules

* Excluded with a reason: consumables/fluids, workshop tools, tuning/irrelevant accessories, services, parts that contradict the vehicle profile (`fuel`, `drive`). Unknown profile attribute → included as "потребує перевірки".
* Placement (side/position/mount) only from the source name; otherwise `not_specified`. Never inferred from trim.
* OEM normalisation (`normalize_oem`): spaces/dots removed; `(16X)` stored as quantity; letter suffix (`S1`, `SK`, `(C)`) and `-0` on 8-digit numbers stored as suffix; `-d` on a ≤7-digit base joined; zero padding removed; non-numeric kept and flagged. **Every original string is kept** (`raw`).
* OEM statuses: `source_linked` (own source link), `cross_type_conflict` (same code on a different function — never copied between types), `needs_review` (non-numeric/short). OEM scope is `type_only` unless the name states a placement.
* Duplicate source ids of one function merge into one type; their OEM and ids move to it (`merged_source_ids`).
* Aleto adds OEM only to the exact canonical type, with provenance; unverified matches are not promoted.

## Contract `carpot.catalogue.contract.v1`

`contract(catalogue)` → `{contract, engine, vehicle_profile, types[], aliases[], excluded[], unresolved[], content_sha256}`.
`types[]`: `canonical_type_id, name_uk, category, subcategory, kind, source_ids, merged_source_ids, sources, source_category, placement{side,position,mount,status}, applicability, unverified, oem[]`.
`oem[]`: `code, raw[], qty[], suffixes[], source, level, source_ids, flags, status, scope, conflicts_with_types?, possible_variant_codes?`.
`content_sha256` over the canonical JSON: the same input gives the same hash (idempotent publication); `validate_contract` rejects a wrong version, a tampered body, duplicate (type, placement), invalid OEM. Publication = write the validated payload as a new versioned snapshot and switch the active pointer in one transaction; rollback = switch back to the previous snapshot (the existing canonical snapshot mechanism). Warehouse code for that switch is Codex's layer.

CLI: `python -m app.services.data_engine INPUTS.json OUT_DIR` → `catalogue.json/.csv`, `excluded_and_unresolved.csv`, `oem_normalization.csv`, `no_loss_proof.json`, `stats.json`.

## Control vehicle (ktype 107555, T6 AWD petrol)

450 source types (Plan.parts 445, Oracle 113, shared 108, only Plan.parts 337, only Oracle 5) → 412 included (405 primary + 7 duplicates), 38 excluded (accessory 14, fluids 13, tools 7, services 2, incompatible with vehicle 2), 0 unresolved; 12 categories, 56 subcategories, 405 constructive types, 405 placements (none stated in names), 0 new types.

OEM: 372 distinct source strings → 301 distinct normalised codes (334 type-code links). Types with OEM 77 (confirmed 70), without OEM 328. Statuses: `source_linked` 272, `cross_type_conflict` 61, `needs_review` 1 (`FBOE7`). Quantity marks 5, suffixes 10, zero padding 1, merged spellings 65. No source id and no source OEM string is lost (`no_loss_proof.json`).

Applicability: 301 "Лише Plan.parts, потребує підтвердження", 99 "Підтверджено Oracle і Plan.parts", 5 "Підтверджено Oracle".

## Tests

`warehouse/backend/tests/test_data_engine.py`: 22 tests on the real control-vehicle data and the 632-type fixture (no mocks): counts, no-loss proof, exclusions with reasons, profile-driven diesel/AWD decisions, placement only from names, OEM normalisation and conflicts, duplicate merge, exact-type OEM, idempotent hash, tamper detection, CSV columns, no make-specific words in the engine. 22 passed locally; CI status is reported with the PR.

## Limits

* Aleto OEM enrichment is implemented and tested but not run: it needs an owner-run read-only extraction of verified mappings.
* Plan.parts-only types (301) stay "потребує підтвердження" until Oracle or Aleto confirms.
* No Plan.parts category data for BMW/Toyota/Renault/DAF was available; the engine has no make-specific rules (tested) and was also run on the 632-type heavy-vehicle fixture (576 primary types, no unresolved, no loss).
* 28 distinct OEM codes (61 links) sit on more than one function (e.g. wheel bolt ids 657/2070, valve stem ring/set, sensor group 31355973/31405340/31432308); they are flagged `cross_type_conflict` and never copied between types. Source names of ids 657 ("Wheel Stud" / "Болт крепления колеса") and 2070 ("Wheel Bolt") are an open owner decision.
* The 12 CarPot categories / 61 subcategories are used as-is; 11 reviewed Oracle subcategories are finer.

## Rollback

Revert the commits above (new files plus the registration block in `canonical_rules.py` and one synonym alias). The rule fingerprint changes with the vocabulary, so the canonical snapshot republishes on the next deploy of either state. Production is not affected: nothing was deployed.
