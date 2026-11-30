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
