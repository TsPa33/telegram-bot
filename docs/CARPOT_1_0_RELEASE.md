# CarPot 1.0 integration release

| Input | Pinned revision |
| --- | --- |
| Product, PR #606 and tag `carpot-product-1.0-accepted` | `b78d463ce1624a46723607678f22c37e1d4770e3` |
| Data Engine, PR #605 | `a0c81bd7b2bce94c519791df520e65fcc5ff9ef9` |
| Common ancestor | `bd958b8f120a8c638ba9fdbfde5dbf7527ae3b75` |
| Warehouse contract | [carpot.catalogue.contract.v1](CARPOT_CATALOGUE_CONTRACT_V1.md) |

Use the exact reviewed Draft PR head as the release checkpoint. Record that SHA with the Warehouse API and web image digests, staging database backup ID, Alembic revision and active catalogue hash per test profile before rollout.

## Catalogue and receipt

VIN, catalogue and manual intake use the same publisher after the operator confirms a source modification. Intake without a confirmed source modification keeps the established base-plan path. The producer consumes the checked Oracle graph, previously cached Plan.parts category responses and the tenant's locally saved Aleto evidence. An outage in the Oracle graph lookup can reuse a valid saved catalogue after the modification is confirmed. An unavailable directory can require retrying source selection. Keep paid category and VIN calls disabled for the release smoke test.

Warehouse validates the producer contract, payload SHA-256 and confirmed profile before publishing. Each account and modification profile has an active catalogue pointer and immutable snapshots identified by content SHA. Publishing and activating use the same account-scoped transaction lock and compare the expected active SHA. An already published SHA returns the stored snapshot without undoing a rollback. New donors use the active snapshot. Existing dismantling plans, stock items and order lines retain their catalogue origin.

Source-linked OEM is evidence for the modification. Aleto generation candidates, cross-type conflicts and entries that need review remain reference evidence. Warehouse receives a part once the operator confirms physical presence and enters an actual quantity. A missing OEM or recommended price does not prevent receipt or sale. The operator enters the sale price using the existing sale flow.

## Staging rollout after approval

1. Record the current staging web and API deployment IDs and database revision. Confirm the exact Draft PR head passed CI and verify that the existing Warehouse staging services and private database are in the staging environment. Capture a restorable backup of that database.
2. Build Warehouse API and web from the reviewed head. Apply the Warehouse schema upgrade to `a20261203001`. It adds `catalogue_contract_snapshots`, `catalogue_contract_heads` and `parts.catalogue_origin` and permits null planned quantities. Confirm health and the packaged Alembic head with the catalogue flag off.
3. In staging only, enable `WAREHOUSE_DATA_ENGINE_ENABLED` for the API. Keep `PLAN_PARTS_ENABLED=false` and market price lookup disabled. Check the existing staging-only Oracle adapter access.
4. Use an isolated staging account for smoke testing. Confirm a Volvo T6 AWD donor and publish the owner-approved payload via `POST /api/v1/vehicles/{id}/catalogue-contract` with the observed `expected_active` hash. Confirm the next donor pins the exact owner payload. Retain the export in the approved test-data location. Exercise another source modification and verify the desktop and mobile receipt-to-sale path, name and OEM search, stock cards and manual sale price.
5. Record catalogue hashes, migration revision, exact Git SHA, image digests and smoke-test evidence before staging acceptance.

## Rollback

- For a catalogue incident, use `POST /api/v1/vehicles/{id}/catalogue-contract/activate` with the desired historical `target` and the observed `expected_active`. Verify the active hash and test a new donor. Existing parts, orders and donors continue to reference their original snapshots.
- For an application incident, disable `WAREHOUSE_DATA_ENGINE_ENABLED` to stop new contract intake and publication while existing pinned flows remain readable. Keep the additive schema. Roll back only to an image verified to handle existing pinned donors, or ship a forward fix using the same schema. Rehearse any pre-integration image restore against a staging backup and reconcile staging writes made after its recovery point.
- The schema downgrade blocks when contract history exists. Keep the backup and original deploy IDs available for recovery. Catalogue rollback never deletes stock or order history.
