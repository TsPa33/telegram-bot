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

* Excluded with a reason: consumables/fluids, workshop tools, tuning/irrelevant accessories, services, parts that contradict the vehicle profile (`fuel`, `drive`, `transmission`, `mixture`, `brakes`, `steering`). Unknown profile attribute → included as "потребує перевірки".
* `placement` (side/position/mount) only from the source name; otherwise `not_specified`. "заднього виду" and "заднього ходу" name a function, not the rear axle.
* `positions[]` are the physical places, each with its `evidence`: `source_name`, `master_construction` (Master placement scheme applied to the reviewed construction reference named in `vehicle_profile`), `market_title` (place stated in an Aleto title). The name limits the other two. `quantity` is the number of places and is set only when the Master scheme is complete; a pack mark such as `(16X)` is never a quantity. Missing facts are listed in `position_missing`.
* Wheel Stud (657, "Колісна шпилька") and Wheel Bolt (2070, "Колісний болт") are two constructive types (owner decision). Shared OEM stays on both as `cross_type_conflict`.
* OEM normalisation (`normalize_oem`): spaces/dots removed; `(16X)` stored as quantity; letter suffix (`S1`, `SK`, `(C)`) and `-0` on 8-digit numbers stored as suffix; `-d` on a ≤7-digit base joined; zero padding removed; non-numeric kept and flagged. **Every original string is kept** (`raw`).
* OEM statuses: `source_linked` (Oracle link to the modification), `generation_candidate` (only Aleto offers of the generation; never promoted automatically), `cross_type_conflict` (same code on a different function — never copied between types), `needs_review` (non-numeric/short or weak market evidence). OEM scope is `type_only` unless the name states a placement.
* Duplicate source ids of one function merge into one type; their OEM and ids move to it (`merged_source_ids`).
* Aleto adds OEM and observed places only to an existing type: shared classifier first, then the reviewed table of title beginnings. Every offer gets one decision (`aleto_decisions.json`): used, analogue, other engine/powertrain/drive, another place than the type, no OEM, function outside the catalogue, not recognised. No prices, no analogue articles, no new canonical types.
* A function the sources do not list may join the catalogue only as an existing Master type from the reviewed table `data/aleto_outside_types_v1.tsv`, and only when at least two independent original offers with an OEM name the model, cover the vehicle year, do not contradict the powertrain and, for engine-dependent parts, name the engine. Such a row has `sources: ["aleto"]`, `unverified: true`, modification status `unknown` and candidate OEM only.
* `positions[].oem` carries no confirmation; the status is in `oem[]`, and `validate_contract` rejects a position code without an entry there.
* OEM `fitment`: `modification` (the Oracle article is linked to the vehicle) or `generation` (an Aleto offer of the model generation). A generation OEM is a candidate for the vehicle, not proof.
* `applicability_detail.modification` (is the type linked to the K-Type) and `applicability_detail.vin_configuration` (equipment of one VIN, always `not_verified` here; `depends_on_equipment` true/false/null = not assessed) are separate. `blocks_receiving` is always false: a missing OEM or VIN check never blocks a type.

## Contract `carpot.catalogue.contract.v1`

Field-by-field guide for the consumer: `docs/CARPOT_CATALOGUE_CONTRACT_V1.md`.

`contract(catalogue)` → `{contract, engine, vehicle_profile, types[], aliases[], excluded[], unresolved[], content_sha256}`.
`types[]`: `canonical_type_id, name_uk, category, subcategory, kind, source_ids` (one integer, the primary source id, or null when the Master type has none)`, merged_source_ids, sources, source_category, placement{side,position,mount,status}, positions[]{position,side,mount,unit,label_uk,evidence,oem}, quantity, position_missing, applicability, unverified, applicability_detail{modification,vin_configuration,blocks_receiving}, oem[]`.
`oem[]`: `code, raw[], qty[], suffixes[], source, also_from?, level, source_ids, flags, status, scope, fitment, articles?, offers?, title_years?, conflicts_with_types?, possible_variant_codes?`.
`content_sha256` over the canonical JSON: the same input gives the same hash (idempotent publication); `validate_contract` rejects a wrong version, a tampered body, duplicate (type, placement), invalid OEM, positions or applicability. The fields added in engine `v1.1` are additive; the contract version is unchanged and had no consumer before. Publication = write the validated payload as a new versioned snapshot and switch the active pointer in one transaction; rollback = switch back to the previous snapshot (the existing canonical snapshot mechanism). Warehouse code for that switch is Codex's layer.

CLI: `python -m app.services.data_engine INPUTS.json OUT_DIR` → `catalogue.json/.csv`, `positions.csv`, `excluded_and_unresolved.csv`, `oem_normalization.csv`, `no_loss_proof.json`, `stats.json`; with `aleto_offers` in the input also `aleto_decisions.json`, `aleto_outside_types.json` (one decision per outside type) and `stats_before_aleto.json`. All files are read and written as explicit UTF-8, so `PYTHONUTF8` is not needed.

## Control vehicle (ktype 107555, T6 AWD petrol)

450 source types (Plan.parts 445, Oracle 113, shared 108, only Plan.parts 337, only Oracle 5) → 405 included (398 primary + 7 duplicates), 45 excluded (accessory 14, fluids 13, incompatible with vehicle 9, tools 7, services 2), 0 unresolved. No source id and no source OEM string is lost (`no_loss_proof.json`). 27 existing Master types join from the market, so the final catalogue has 425 types; no canonical type was created.

**Incompatible with the vehicle.** Besides 3894 and 3904 (diesel injection), seven Plan.parts types contradict attributes of the control vehicle. None of them has an Oracle link.

| Attribute | Evidence | Excluded |
|---|---|---|
| `transmission: automatic` | Aleto offers of the TG-81 automatic for "XC90 16-22 AWD T6", no manual gearbox among 7 262 offers | 249, 3990, 4401 |
| `mixture: direct_injection` | high-pressure fuel pump and injectors offered for T6 | 205 carburettor flange gasket |
| `brakes: disc` | reviewed Master reference, disc brakes on both axles | 70 drum brake shoes |
| `steering: electric` | electric steering racks offered for XC90 16-23 | 12 hydraulic pump, 8313 its seal set |

**Aleto.** 7 262 offers linked to the 2016+ generation (4 485 from the packaged `aleto/v1`, 2 777 from the later local parser database). 2 136 used, 4 474 function not recognised, 290 analogues, 257 other engine/powertrain/drive, 58 outside the catalogue, 43 another place, 4 without OEM.

**The 583 offers outside the catalogue** belong to 49 canonical types:

| Decision | Types | Offers |
|---|---|---|
| added as an existing Master type | 27 | 469 |
| same function already in the catalogue (20, 56, 332, 832, 1194), evidence moved there | 5 | 56 |
| not enough proof for this vehicle | 14 | 28 |
| identity not proven: coolant valve, coolant hose/pipe, steering-column switch | 3 | 30 |

492 of these offers are now used, 33 were rejected as analogues or another engine, 58 stay outside.

| | before Aleto | after Aleto |
|---|---|---|
| categories / subcategories | 12 / 55 | 12 / 58 |
| constructive types | 398 | 425 |
| physical positions (types with positions) | 78 (45) | 253 (102) |
| types with a proven quantity | 39 | 41 |
| types with OEM | 77 | 198 |
| types with a confirmed OEM (`source_linked`) | 70 | 69 |
| types with OEM of the generation only | 0 | 121 |
| types without OEM | 321 | 227 |
| distinct normalised OEM codes | 301 | 893 |
| conflicting codes / types with a conflict | 28 / 14 | 33 / 22 |
| OEM links `source_linked` / `generation_candidate` / `needs_review` | 272 / 0 / 1 | 268 / 471 / 121 |
| excluded | 45 | 45 |

Aleto confirms no type by itself. Confirmed OEM drops by one type because Aleto shows the same code on another function, which makes it a conflict. Quantity counts places of the Master scheme and stays unknown for the cabin blower (2669), where the market shows a second unit for the third row.

Applicability to the modification: 99 confirmed by Oracle and Plan.parts, 5 by Oracle, 88 linked by K-Type with market evidence of the generation, 206 linked by K-Type only, 27 known from the market only. Dependence on equipment: 69 yes, 49 no, 307 not assessed. `unverified` is true for 321 types; no type is blocked.

### Reproducing the result

`python -m app.services.data_engine inputs.json OUT_DIR` from `warehouse/backend`. The input holds the Plan.parts and Oracle rows (the same data as the repository fixtures), the vehicle profile and the Aleto offers (article, title, OEM, condition, category path; no prices, no customer data). It stays outside this public repository because 2 777 offers come from an unpublished crawl.

* `inputs.json` SHA-256: `c2a066d6edd3a05b062034a3424607234973272322a29ea3ed2110a3c968e86e`
* `catalogue.json` `content_sha256`: `42f481e05ebe7d59ecf022ad2405688540314259ce57e54de7e2c8c68e36fcb7`

Output files use UTF-8 and LF on every system, so equal input gives equal files. From the repository alone the tests reproduce the enrichment on the packaged 4 485 offers.

## Tests

`warehouse/backend/tests/test_data_engine.py`: 40 tests on the real control-vehicle data, the packaged Aleto data and the 632-type fixture (no mocks). New: wheel stud/bolt, real Aleto enrichment without loss, one decision per offer, positions and quantity, modification versus VIN equipment, incompatible parts, outside types, position OEM without false confirmation, CLI in a non-UTF-8 environment. They run without a database: `python -m pytest -q tests/test_data_engine.py --noconftest`. The full `warehouse-full` suite needs PostgreSQL and runs in CI; the `warehouse-full` limit is 60 minutes because the suite takes 28–35 minutes and was cut at 35.

## Limits

* 227 types have no OEM and 323 have no proven physical place: the sources do not state them, and the Master has no placement scheme for most of them.
* A generation-level OEM can differ by year, trim or engine when the title does not say so. VIN equipment is not verified for any type.
* Kept as separate types by owner decision: 950 / 1180 shock absorber mounts, and 1914 mirror glass / 1915 mirror element while no attribute proves them identical. 31368143 sits on the main (1260) and the auxiliary (1351) water pump and is marked as a conflict.
* 17 canonical types (58 offers) stay outside the catalogue, with the reason in `aleto_outside_types.json`.
* 4 474 offers have no recognised function. They are kept in `aleto_decisions.json` for later work; the vocabulary was not widened for them.
* Warehouse does not consume the contract yet, so its handling of candidate OEM has to be checked at joint acceptance.
* Catalogue extension is closed with this package.
* No Plan.parts category data for BMW/Toyota/Renault/DAF was available; the engine has no make-specific rules (tested) and was also run on the 632-type heavy-vehicle fixture (576 primary types, no unresolved, no loss). The reviewed title beginnings are written for Aleto titles.
* The 12 CarPot categories / 61 subcategories are used as-is; 11 reviewed Oracle subcategories are finer.

## Rollback

Revert the commits above (new files plus the registration block in `canonical_rules.py` and one synonym alias). The rule fingerprint changes with the vocabulary, so the canonical snapshot republishes on the next deploy of either state. Production is not affected: nothing was deployed.
