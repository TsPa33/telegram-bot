# `carpot.catalogue.contract.v1` — Data Engine → Warehouse

Producer: `warehouse/backend/app/services/data_engine.py` (`contract`, engine `carpot.data-engine.v1.1`). Consumer: Warehouse. The payload is the file `catalogue.json` of a CLI run or the return value of `contract(build_catalogue(...))`. Warehouse reads it and never normalises part names or OEM again.

## Accepting a payload

1. Call `validate_contract(payload)`. Publish only when it returns an empty list; it checks the version, the hash, duplicates, positions, applicability and OEM.
2. Use `content_sha256` as the idempotency key: the same hash means there is nothing to publish.
3. Write a new versioned snapshot and switch the active pointer in one transaction. Rollback is switching back. This step is Warehouse code and does not exist yet.

## Top level

| Field | Meaning |
|---|---|
| `contract`, `engine`, `content_sha256` | version, producer, hash of everything else |
| `vehicle_profile` | `ktype`, `fuel`, `drive`, `engine_labels`, `construction_reference` the payload was built for |
| `types[]` | the catalogue, one row per constructive type and named place |
| `aliases[]` | `source_id → duplicate_of, canonical_type_id`: source ids merged into another type |
| `excluded[]`, `unresolved[]` | source types that are not parts for this vehicle, with `reason` and `reason_uk`; not for receiving |

## `types[]`

| Field | Type | Use |
|---|---|---|
| `canonical_type_id` | UUID string | stable identity of the function; key of the stock card |
| `name_uk`, `category`, `subcategory` | string | display as is |
| `kind` | string | `part` or `kit` |
| `source_category` | string | category name of the source, for reference only |
| `source_ids` | **one integer or null** | primary Plan.parts `pt_id` = Oracle PRD (the name is plural for historical reasons); null when the Master type has no such id. Use `canonical_type_id` as the key |
| `merged_source_ids` | integer[] | further source ids of the same function |
| `sources` | string[] | `oracle`, `plan.parts`; `["aleto"]` alone = a Master type seen only on the market of this generation |
| `placement` | `{side, position, mount[], status}` | only what the source name says; part of the row key |
| `positions[]` | see below | physical places to offer in the UI; empty = not known, let the user choose |
| `quantity` | integer or null | number of places; null = not proven, never replace it with 1 |
| `position_missing` | string[] | facts the Master lacks |
| `applicability` | string | Ukrainian label for display only; do not branch on it |
| `unverified` | bool | true for every type without an Oracle link or with an open vehicle attribute |
| `applicability_detail` | see below | branch on this |
| `oem[]` | see below | may be empty; a missing OEM never blocks a type |

The unique key of a row is `canonical_type_id` + `placement.side` + `placement.position` + `placement.mount`.

**`positions[]`**: `position` (`front`/`rear`/`unknown`), `side` (`left`/`right`/`unknown`), `mount[]` (`upper`/`lower`/`inner`/`outer`), `unit` (integer or null), `label_uk`, `evidence[]` (`source_name`, `master_construction`, `market_title`), `oem[]` (codes whose offers state this place).

**A code in `positions[].oem` carries no confirmation.** It only says where a market offer places the part. Look up its `status` in `types[].oem[]` and treat it by that status; `validate_contract` guarantees that the entry exists. Never store it as a confirmed OEM of the place.

**`applicability_detail`** holds two independent answers:

* `modification.status`: `confirmed` (Oracle and Plan.parts), `confirmed_single_source` (Oracle), `linked_with_market_evidence` and `linked_single_source` (Plan.parts K-Type only), `needs_vehicle_attribute`, `unknown` (nothing links the type to the modification; always so for `sources: ["aleto"]`).
* `vin_configuration.status` is always `not_verified`; `depends_on_equipment` is `true`, `false` or `null` (not assessed), with `reasons[]`. A VIN decision belongs to Warehouse.
* `blocks_receiving` is always `false`.

## `oem[]`

| Field | Meaning |
|---|---|
| `code` | normalised number; search and compare by it |
| `raw[]` | original spellings, always kept |
| `source`, `also_from[]` | `oracle` or `aleto`; further sources of the same code |
| `fitment` | `modification` or `generation` |
| `status` | see below |
| `conflicts_with_types[]` | other `canonical_type_id` with the same code |
| `level`, `flags`, `qty`, `suffixes`, `scope`, `source_ids`, `articles`, `offers`, `title_years`, `possible_variant_codes` | provenance; `qty` is a pack mark, not a quantity per vehicle |

| `status` | Meaning | Warehouse behaviour |
|---|---|---|
| `source_linked` | Oracle links the number to this type and modification | may be shown as the OEM of this vehicle |
| `generation_candidate` | seen only on market offers of the model generation | suggest as a candidate; a person confirms it against the part |
| `cross_type_conflict` | the same number sits on several functions | never resolve a type from this number alone |
| `needs_review` | odd number or weak evidence | do not use automatically |

**A candidate is never promoted automatically.** The number of offers does not matter, and `validate_contract` rejects `source_linked` with `fitment: generation`.

## Decided identities

657 wheel stud and 2070 wheel bolt, 1914 mirror glass and 1915 mirror element, 950 and 1180 shock absorber mounts are separate types. Do not merge them in Warehouse.

## Not in the contract

Prices, analogue articles, stock, VIN decoding, and any confirmation of one vehicle's equipment.
