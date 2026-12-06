# CarPot Data Studio 1.0: checkpoint

Branch `feature/carpot-data-studio`, Draft PR #620 (base `release/carpot-1.0-unified`). Production is unchanged.
Contracts: `carpot.price-lookup.v1` (Warehouse), `carpot.data-studio.v1` (hub ↔ agent ↔ CRM).

## Architecture

```
Warehouse API (Railway) ──point jobs──▶ carpot-price-queue (Railway, PostgreSQL schema price_queue)
CRM Control Center ──admin token──▶      │  Data Studio hub: agents, commands, hourly metrics
                                         ▲
             outbound HTTPS only ────────┘
Debian d13-srv: Price Worker + CRM agent + Aleto queue (Catalogue Studio parser) + daily backup
```

No port is opened on Debian, and SSH is not a working channel. Every token is a separate secret, so one token cannot open another role's routes.

## Price Engine matching (critical)

Priority: exact OEM with its type → exact OEM whose title type is not recognised → recognised type with the same number.
- Another recognised type is rejected even when the number matches.
- Conditions are never mixed.
- Other numbers do not dilute a reference built from exact numbers (`other_number`).
- A bare unit is not priced as an assembly.
- One card on two language pages counts as one offer.

Audit: `python -m price_engine.oem_audit --database ... --out ... --control ...`.

The control requests (parser base plus the release supplement):

| OEM | Part | Answer |
|---|---|---|
| 31493402 | насадка глушника | 1 exact offer → 5915 (an exact one; offers with two other numbers at 2048 no longer count) |
| 36050869 | АКПП | 14 of 19 → 36 920.14 (34 580..38 675) |
| 31451830 | амортизатор пер. лів. | 2 of 18 → 3712. Both are used originals with this OEM; the source sells the same number for both sides. |
| 36012527 | двигун | 8 of 31 → 109 386.88. The rest are defective, bare blocks or other conditions. |
| 31381637 | ключ балонний | 5 of 7 → 490 (455..603) |

Coverage over 21 599 OEMs / 50 543 offers:

| | Old matching | New matching |
|---|---|---|
| OEMs with a price | 2 695 | 15 023 |
| OEMs with ≥3 offers | 501 | 2 153 |
| Accepted offers | 5 486 | 26 941 |

## Data reconciliation

Release CSVs: 126 407 rows, 50 992 offers, 21 671 OEMs (manifest SHA-256 checked). Parser SQLite: 47 546 offers, 304 110 history rows.
- All 47 546 SQLite offers are in the CSVs, with the same observation time.
- 3 446 offers (from the 27.10 collection) exist only in the CSVs. They are written to `release_supplement.sqlite3` in the Studio schema (9 742 rows; 116 665 known rows skipped), and the parser database is not changed.
- The Railway price base (imported 2026-12-04) is these same CSVs, so it lacks no offer that SQLite has. The extra price-history points in SQLite are history of the same offers.

## «Взнати ціни» (Warehouse)

`POST /api/v1/parts/{id}/price-lookup` searches. `GET` only reads and never starts a search.

How an answer is found:
- **used:** shared base → a Debian job (point priority) → stored answer.
- **new:** confirmed catalogue price (currency kept, e.g. CNY) → a paid point request, only within the daily budget (default 0 = off).

What is stored and shown:
- TTL: new 90 days, used 30 days. One paid call per number and period; no private data in the shared rows.
- States: пошук ціни / ціна знайдена / очікується оновлення / немає достатньо пропозицій / ціна тимчасово недоступна.
- Own price: never changed.
- Provenance: shown to the platform administration only.

## Debian layout (after the admin block and the migration)

| Path | What |
|---|---|
| `/opt/carpot/app/releases/src-<sha>`, `current` → active | code (carpot-deploy) |
| `/opt/carpot/etc/{price-worker,data-studio-agent}.json`, `*.env` (0600) | config, secrets (never printed) |
| `/srv/carpot/data/aleto/*.sqlite3` | parser database + release supplement |
| `/srv/carpot/cache/{price-worker,point-search}` | engine caches (limit 20 GB) |
| `/srv/carpot/{exports,logs,archive}` | exports (30 days), logs (logrotate 12 weeks), originals (kept) |
| `/srv/carpot-backup` | daily consistent copy, integrity_check + SHA-256, 14 kept |

Units (all run as `carpot-deploy`, `RequiresMountsFor=/srv`):
- `carpot-data-studio-agent`
- `carpot-price-worker`
- `carpot-aleto-backup.timer`
- `carpot-aleto-queue`: not enabled. Mass parsing starts only by the owner's decision.

The queue does not start below 15 GB / 10 % free on `/srv`, and the agent stops it when space runs low. On 401/403/429/CAPTCHA the queue stops with exit 3 and waits for «Продовжити».

Sudo: `/etc/sudoers.d/carpot-data-studio` allows only start/stop of these units.

Order of steps:
1. Owner: `data_studio/deploy/ADMIN_BLOCK.sh` as root (one paste).
2. Owner: `Set-PriceQueueSecrets.ps1` (6 secrets, Railway + Debian).
3. carpot-deploy: `data_studio/deploy/migrate_to_srv.sh`.
4. Start the agent and the worker: `sudo -n systemctl start carpot-data-studio-agent.service carpot-price-worker.service`.

Restore:
- Code: `ln -sfn releases/<previous> /opt/carpot/app/current`.
- Data: stop the units; the original stays in `/opt/carpot/data.pre-srv-<stamp>`; restore the link or copy back a `/srv/carpot-backup` copy (check its `.json` manifest SHA-256).
- Staging DB: `pre-data-studio-warehouse-20261205.dump` on the volume of `warehouse-backup-a39ecfb6`.

## Open items

- Price queue secrets and the Debian admin block wait for the owner. Until then the queue service fails its healthcheck.
- CRM Data Studio is deploy-ready. The CRM preview under acceptance was not redeployed. On deploy set:
  - `CONTROL_CENTER_DATA_STUDIO_URL=https://carpot-price-queue-warehouse-staging.up.railway.app`
  - `CONTROL_CENTER_DATA_STUDIO_TOKEN=${{carpot-price-queue.DATA_STUDIO_ADMIN_TOKEN}}`
- Compare/sync packages are still prepared in Catalogue Studio; moving them into the CRM is not done.
- Mass parsing waits for a separate owner permission. Queue now: AUDI Q7 paused at 669 pages / 7 949 offers (`queue.resume` continues it), 523 queued, 3 failed on network errors (`queue.retry`), no source block.
- Paid PartsBond lookups for «Взнати ціни» stay off (limits 0) until the owner sets a budget.

## Acceptance on staging (2026-12-05)

- Debian: data on `/srv/carpot` (verified), agent and Price Worker active, first backup verified. CRM `carpot-control-preview` runs this branch (deployment `cffd8cb1`; rollback: redeploy `28107489`).
- «Взнати ціни» end to end: three owner clicks reached the queue, the Debian worker and back in about 4 s each. All three parts had no OEM.
  - Air vent deflector and Alfa Romeo 147 heater flap: no matching offers in the data.
  - Wheel bolt cap: offers titled «Заглушка ковпачок колісного болта…» exist, but the title type dictionary does not recognise them, so a request without OEM cannot use them. With an OEM, exact matching applies. Extending the type aliases is catalogue (layer 3) work, not done here.
- Fixed during acceptance: release supplement offers had a nameless catalogue and could join requests for other models. They now join their model's source catalogue (`742aadb8`). Coverage figures are unchanged.

## Stage 2: Catalogue Intelligence & CRM (2026-12-05/06)

Full report: `docs/audit/STAGE2_CATALOGUE_INTELLIGENCE_REPORT.md`.

- Market evidence flows Debian agent → hub (`studio_evidence`) → Warehouse (`market_evidence_*`, migration `d20261206001`, worker every 5 min) → catalogue preparation / `market-catalogue-refresh`. Staging holds 48 catalogues / 105 437 offers.
- Universal title classifier (`market_classifier.py`, `market_title_aliases_v1.tsv`): recognised offers 4.6 % → 50.5 % across 4 makes.
- Market candidates join the dismantling plan only as `market_status="candidate"`, unverified; offer OEM is never confirmed for a modification.
- Queue tiers P0–P4 are shown in the CRM; the queue is not started (mass parsing still needs the owner).
- Debian release `src-b326f42d` (rollback `src-742aadb8`). Staging DB backup: `/backup/pre-stage2-market-evidence-20261205.dump` on `warehouse-backup-a39ecfb6`.
- Open: the engine identity of donor 49 (T8 selected manually vs B5 MHEV by VIN and intake) needs the owner's physical check; a "change modification" action and a picker warning belong to Codex.
