# CarPot Master Catalogue 0.46 staging registry dry-run

Keep `Invoke-CarPotDryRun.ps1` and `registry.sql` together. The package requires
Windows PowerShell 5.1, the PostgreSQL client psql, an open Warehouse staging
SSH tunnel on 127.0.0.1:55436, and the existing staging `DATABASE_URL` in the
current PowerShell process. The target database is `warehouse`.

```powershell
powershell.exe -NoProfile -File .\Invoke-CarPotDryRun.ps1
```

If psql is installed outside PATH, pass `-Psql` with the full path to psql.exe.

The SQL contains the six authorized Warehouse UUIDs and three candidate PRD
checksums derived from the 0.46 manifest. It returns one JSON report and rolls
back the transaction. The report distinguishes types already present in
PostgreSQL from types declared in the Warehouse source registry. Send the JSON
report only. The package checks the staging registry for this initial batch.
Catalogue fitment, OEM evidence, and plan acceptance are separate checks.

For the expanded batch, keep `registry-contextual.sql` next to the runner and
use `-Contextual`. It checks 64 explicitly selected UUIDs and 72 expected PRD
checksums. The initial `registry.sql` remains available for reproducing the
first batch. Unmatched or ambiguous taxonomy entries remain outside this batch.

## Consolidated release verification

Use the integration checkout and a Python environment with the Warehouse
requirements. From `warehouse/backend`, with the staging SSH tunnel open on
port 55436 and `DATABASE_URL` set in PowerShell, run:

```powershell
powershell.exe -NoProfile -File .\scripts\master-dry-run\Invoke-CarPotReleaseDryRun.ps1 -Package 'C:\CarPot\source-046'
```

The package directory is the extracted, manifest-verified handoff. The command
can reuse existing artifacts with `-Reference` and `-PreparedAleto`. It returns
one JSON response for taxonomy and price observations and leaves PostgreSQL
unchanged. The previously released SQL scripts verify only their original
batches. If the Oracle connector truncates acceptance graphs, pass
`-OracleCaptures` with a directory outside the checkout. This also runs the
same authenticated read-only Catalogue adapter through the locally authorized
Railway CLI and saves the original control graphs for isolated acceptance.

For the controlled write, use the same source and prepared data on the
explicit staging runtime after the binding migration. Run
`python scripts/release_master_catalogue.py REFERENCE PACKAGE ALETO_DIRECTORY --apply`.
The command requires staging and applies the two imports in one transaction.
