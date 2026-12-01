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

Place the original `CarPot_Codex_046_048_Part_01.zip` and
`CarPot_Codex_046_048_Part_02.zip` from the chat attachments in your Downloads
folder. Use `-PartDirectory` if they are elsewhere. From `warehouse/backend`
on the integration branch, run this with the staging SSH tunnel open on port
55436 and `DATABASE_URL` set in the current PowerShell process.

```powershell
powershell.exe -NoProfile -File .\scripts\master-dry-run\Invoke-CarPotReleaseDryRun.ps1 -ResultDirectory 'C:/CarPot/release-result'
```

The runner uses `C:/CarPot/release-venv312/Scripts/python.exe` and
`railway.cmd` by default. It checks the ZIPs against the pinned manifest,
prepares the data in a temporary directory, runs the read-only consolidated
verification and collects the unmodified Oracle control graphs using the
staging Catalogue adapter. Share the resulting `release-evidence.zip`.
It contains `dry-run.json` and any available control capture files. Existing artifacts may
be reused with `-Package`, `-Reference` and `-PreparedAleto`.

The previously released SQL scripts verify only their original batches.

For the controlled write, use the same source and prepared data on the
explicit staging runtime after the binding migration. Run
`python scripts/release_master_catalogue.py REFERENCE PACKAGE ALETO_DIRECTORY --apply`.
The command requires staging and applies the two imports in one transaction.
