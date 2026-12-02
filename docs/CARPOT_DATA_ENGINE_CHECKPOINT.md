# CarPot 1.0 — Data Engine checkpoint

Base: `1e38e0e48397111dfdbced9540a54784b9b6350b` (PR #605). Production, stock data, prices, Codex design: untouched. Nothing deployed.

Commits on `fix/master-catalogue-stabilization` (after the base): `75ef636` curated catalogue data and loader, `d8f6be0` vocabulary registration, `6bb0756` synonyms restored to base, `fe00dc3` engine, `cc704fd` tests, `12b094e` + `dbcde48` control-vehicle fixtures. Every pushed code/data file was compared byte-for-byte with the verified local copy.

## Architecture (no second catalogue)

| Level | Component | Code |
|---|---|---|
| 1 sources | Oracle export, Plan.parts `categories?ktype=`, Aleto accumulated data | read-only inputs |
| 2 adapters | `plan_parts_adapter`, `oracle_adapter` (+ packaged navigation fallback), `aleto_adapter` (evidence only, rows resolved by `aleto_evidence.collect`) | `app/services/data_engine.py`, `aleto_evidence.py`, `data/aleto_head_aliases_v1.tsv` |
| 3 Master Catalogue | one constructive type per function: PRD seed → curated vocabulary → shared classifier → existing type by name → new deterministic type | `canonical_rules.py`, `plan_parts_catalogue.py`, `catalogue_positions.py`, `data/plan_parts_catalogue_uk_v1.tsv` |
| 4 Warehouse | consumes contract only; never re-normalises names, never depends on prices | Codex |

Plan.parts `pt_id` and Oracle PRD share one id space. The curated vocabulary (Ukrainian names, CarPot section/subcategory, kind) registers into the existing classifier (`CATALOGUE_TYPES`), so market titles and source types resolve to the same type ids. Regression on 22 740 market titles: 0 lost, 0 changed, 0 gained; repeated for the acceptance package on 29 922 title/category rows with the same result.

## Rules

* Excluded with a reason: consumables/fluids, workshop tools, tuning/irrelevant accessories, services, parts that contradict the vehicle profile (`fuel`, `drive`, `transmission`, `mixture`). Unknown profile attribute → included as "потребує перевірки".
* `placement` (side/position/mount) only from the source name; otherwise `not_specified`. "заднього виду" and "заднього ходу" name a function, not the rear axle.
* `positions[]` are the physical places, each with its `evidence`: `source_name`, `master_construction` (Master placement scheme applied to the reviewed construction reference named in `vehicle_profile`), `market_title` (place stated in an Aleto title). The name limits the other two. `quantity` is the number of places and is set only when the Master scheme is complete; a pack mark such as `(16X)` is never a quantity. Missing facts are listed in `position_missing`.
* Wheel Stud (657, "Колісна шпилька") and Wheel Bolt (2070, "Колісний болт") are two constructive types (owner decision). Shared OEM stays on both as `cross_type_conflict`.
* OEM normalisation (`normalize_oem`): spaces/dots removed; `(16X)` stored as quantity; letter suffix (`S1`, `SK`, `(C)`) and `-0` on 8-digit numbers stored as suffix; `-d` on a ≤7-digit base joined; zero padding removed; non-numeric kept and flagged. **Every original string is kept** (`raw`).
* OEM statuses: `source_linked` (Oracle link to the modification), `generation_candidate` (only Aleto offers of the generation; never promoted automatically), `cross_type_conflict` (same code on a different function — never copied between types), `needs_review` (non-numeric/short or weak market evidence). OEM scope is `type_only` unless the name states a placement.
* Duplicate source ids of one function merge into one type; their OEM and ids move to it (`merged_source_ids`).
* Aleto adds OEM and observed places only to an existing type: shared classifier first, then the reviewed table of title beginnings. Every offer gets one decision (`aleto_decisions.json`): used, analogue, other engine/powertrain/drive, another place than the type, no OEM, function outside the catalogue, not recognised. No prices, no analogue articles, no new types.
* OEM `fitment`: `modification` (the Oracle article is linked to the vehicle) or `generation` (an Aleto offer of the model generation). A generation OEM is a candidate for the vehicle, not proof.
* `applicability_detail.modification` (is the type linked to the K-Type) and `applicability_detail.vin_configuration` (equipment of one VIN, always `not_verified` here; `depends_on_equipment` true/false/null = not assessed) are separate. `blocks_receiving` is always false: a missing OEM or VIN check never blocks a type.

## Contract `carpot.catalogue.contract.v1`

Field-by-field guide for the consumer: `docs/CARPOT_CATALOGUE_CONTRACT_V1.md`.

`contract(catalogue)` → `{contract, engine, vehicle_profile, types[], aliases[], excluded[], unresolved[], content_sha256}`.
`types[]`: `canonical_type_id, name_uk, category, subcategory, kind, source_ids` (one integer: the primary source id)`, merged_source_ids, sources, source_category, placement{side,position,mount,status}, positions[]{position,side,mount,unit,label_uk,evidence,oem}, quantity, position_missing, applicability, unverified, applicability_detail{modification,vin_configuration,blocks_receiving}, oem[]`.
`oem[]`: `code, raw[], qty[], suffixes[], source, also_from?, level, source_ids, flags, status, scope, fitment, articles?, offers?, title_years?, conflicts_with_types?, possible_variant_codes?`.
`content_sha256` over the canonical JSON: the same input gives the same hash (idempotent publication); `validate_contract` rejects a wrong version, a tampered body, duplicate (type, placement), invalid OEM, positions or applicability. The fields added in engine `v1.1` are additive; the contract version is unchanged and had no consumer before. Publication = write the validated payload as a new versioned snapshot and switch the active pointer in one transaction; rollback = switch back to the previous snapshot (the existing canonical snapshot mechanism). Warehouse code for that switch is Codex's layer.

CLI: `python -m app.services.data_engine INPUTS.json OUT_DIR` → `catalogue.json/.csv`, `positions.csv`, `excluded_and_unresolved.csv`, `oem_normalization.csv`, `no_loss_proof.json`, `stats.json`; with `aleto_offers` in the input also `aleto_decisions.json` and `stats_before_aleto.json`. All files are read and written as explicit UTF-8, so `PYTHONUTF8` is not needed.

## Control vehicle (ktype 107555, T6 AWD petrol)

450 source types (Plan.parts 445, Oracle 113, shared 108, only Plan.parts 337, only Oracle 5) → 412 included (405 primary + 7 duplicates), 38 excluded (accessory 14, fluids 13, tools 7, services 2, incompatible with vehicle 2), 0 unresolved, 0 new types. No source id and no source OEM string is lost (`no_loss_proof.json`).

Acceptance run with real Aleto data: 7 262 offers linked to the 2016+ generation (4 485 from the packaged `aleto/v1`, 2 777 more from the later local parser database, which is not in the repository). 1 644 used, 4 474 function not recognised, 583 function outside this catalogue, 280 analogues, 234 other engine/powertrain/drive, 43 another place, 4 without OEM.

| | before Aleto | after Aleto |
|---|---|---|
| categories / subcategories / constructive types | 12 / 56 / 405 | 12 / 56 / 405 |
| physical positions (types with positions) | 78 (45) | 187 (83) |
| types with a proven quantity | 39 | 38 |
| types with OEM | 77 | 168 |
| of them with OEM linked to the modification / generation only | 77 / 0 | 77 / 91 |
| types with a confirmed OEM (`source_linked`) | 70 | 69 |
| types without OEM | 328 | 237 |
| distinct normalised OEM codes | 301 | 741 |
| conflicting codes / types with a conflict | 28 / 14 | 32 / 20 |
| OEM links `source_linked` / `generation_candidate` / `needs_review` | 272 / 0 / 1 | 268 / 361 / 80 |
| excluded | 38 | 38 |

Aleto confirms no type by itself. Confirmed OEM drops by one type because Aleto shows the same code on another function, which makes it a conflict. Market evidence does not clear `unverified` (301 before and after). Quantity drops by one because the market shows a third-row cabin blower (2669) next to the single unit of the Master scheme.

Applicability to the modification: 99 confirmed by Oracle and Plan.parts, 5 by Oracle, 85 linked by K-Type with market evidence of the generation, 212 linked by K-Type only, 4 need a vehicle attribute (205 carburettor; 249, 3990, 4401 manual transmission). Dependence on equipment: 52 yes, 47 no, 306 not assessed.

### Reproducing the result

`python -m app.services.data_engine inputs.json OUT_DIR` from `warehouse/backend`. The input holds the Plan.parts and Oracle rows (the same data as the repository fixtures), the vehicle profile and the Aleto offers (article, title, OEM, condition, category path; no prices, no customer data). It stays outside this public repository because 2 777 offers come from an unpublished crawl.

* `inputs.json` SHA-256: `7d36f7444912784bdecfcce9426585c6ced12f9578385fc0fa21173323c65960`
* `catalogue.json` `content_sha256`: `3d45388e3f68d7ea1b5b1a4245f5e0d0c72e70059de4afbd92006b185d91eb0c`

Output files use UTF-8 and LF on every system, so equal input gives equal files. From the repository alone the tests reproduce the enrichment on the packaged 4 485 offers.

## Tests

`warehouse/backend/tests/test_data_engine.py`: 36 tests on the real control-vehicle data, the packaged Aleto data and the 632-type fixture (no mocks). New: wheel stud/bolt, real Aleto enrichment without loss, one decision per offer, positions and quantity, modification versus VIN equipment, CLI in a non-UTF-8 environment. They run without a database: `python -m pytest -q tests/test_data_engine.py --noconftest`. The full `warehouse-full` suite needs PostgreSQL and runs in CI; the `warehouse-full` limit is 60 minutes because the suite takes 28–35 minutes and was cut at 35.

## Limits

* 237 types have no OEM and 322 have no proven physical place: the sources do not state them, and the Master has no placement scheme for most of them.
* A generation-level OEM can differ by year, trim or engine when the title does not say so. VIN equipment is not verified for any type.
* Kept as separate types by owner decision: 950 / 1180 shock absorber mounts, and 1914 mirror glass / 1915 mirror element while no attribute proves them identical. 31368143 sits on the main (1260) and the auxiliary (1351) water pump and is marked as a conflict.
* 583 offers have a recognised function that this catalogue does not contain (`outside_type` in `aleto_decisions.json`); they create no types.
* No Plan.parts category data for BMW/Toyota/Renault/DAF was available; the engine has no make-specific rules (tested) and was also run on the 632-type heavy-vehicle fixture (576 primary types, no unresolved, no loss). The reviewed title beginnings are written for Aleto titles.
* The 12 CarPot categories / 61 subcategories are used as-is; 11 reviewed Oracle subcategories are finer.

## Rollback

Revert the commits above (new files plus the registration block in `canonical_rules.py` and one synonym alias). The rule fingerprint changes with the vocabulary, so the canonical snapshot republishes on the next deploy of either state. Production is not affected: nothing was deployed.
