# Тестування, діагностика і розгортання

[Живі ревізії](CARPOT_CURRENT_STATE.md) · [Критерії запуску](CARPOT_RELEASE_BACKLOG.md) · [Дефект bulk](CARPOT_KNOWN_ISSUES.md)

## Підготовка

Візьміть актуальний SHA потрібного компонента. Перевірте `git status`, `git fetch --no-tags origin`, `git rev-parse HEAD`, відкриті PR та власника staging. Використовуйте окремий worktree для роботи, окремі локальні Warehouse і Billing БД для тестів. Full suite створює/скидає схему. БД із даними клієнтів або staging для цього не використовують. Для SQLite parser застосовуйте окрему копію стендових даних. [Склад CI](../../.github/workflows/warehouse-assembly-split-pr5.yml) · [Billing gate](../../.github/workflows/carpot-billing-phase2.yml)

Встановіть Python 3.11 або 3.12 відповідно до job, Node 22 для frontend і PostgreSQL 16 для Warehouse CI. Попередньо створіть локальну порожню тестову БД з суфіксом `_test` та окрему Billing БД у тому ж disposable інстансі. Передайте авторизовані локальні підключення через `CARPOT_LOCAL_WAREHOUSE_TEST_URL` (SQLAlchemy PostgreSQL + psycopg) і `CARPOT_LOCAL_BILLING_TEST_DSN` (psycopg DSN). Зберігайте значення поза репозиторієм. Workflow показує, як підготувати fixture. [Billing CI fixture](../../.github/workflows/carpot-billing-phase2.yml)

### Linux

```bash
set -e
repo_root="$(git rev-parse --show-toplevel)"
: "${CARPOT_LOCAL_WAREHOUSE_TEST_URL:?Supply a disposable local Warehouse test DSN}"
: "${CARPOT_LOCAL_BILLING_TEST_DSN:?Supply a disposable local Billing test DSN}"
cd "$repo_root"
python3 -m venv .venv-carpot
test_python="$repo_root/.venv-carpot/bin/python"
"$test_python" -m pip install -r warehouse/backend/requirements.txt psycopg2-binary==2.9.9
export WAREHOUSE_TEST_DATABASE_URL="$CARPOT_LOCAL_WAREHOUSE_TEST_URL"
export WAREHOUSE_DATABASE_URL="$WAREHOUSE_TEST_DATABASE_URL"
export CARPOT_BILLING_TEST_DSN="$CARPOT_LOCAL_BILLING_TEST_DSN"
export PYTHONPATH="$repo_root:$repo_root/warehouse/backend"
cd warehouse/backend
"$test_python" -m pytest -q tests/test_receipt_category_chain.py tests/test_plan_source_position.py tests/test_paid_vin_offer.py tests/test_unified_catalogue.py
"$test_python" -m pytest tests unit_tests -q --tb=short
```

### Windows PowerShell 5.1

```powershell
$ErrorActionPreference = 'Stop'
$RepoRoot = (git rev-parse --show-toplevel).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Run from the repository' }
if (-not $env:CARPOT_LOCAL_WAREHOUSE_TEST_URL -or -not $env:CARPOT_LOCAL_BILLING_TEST_DSN) {
    throw 'Supply disposable local Warehouse and Billing test DSNs'
}
Set-Location $RepoRoot
py -3.12 -m venv .venv-carpot
if ($LASTEXITCODE -ne 0) { throw 'venv failed' }
$TestPython = Join-Path $RepoRoot '.venv-carpot\Scripts\python.exe'
& $TestPython -m pip install -r warehouse/backend/requirements.txt psycopg2-binary==2.9.9
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
$env:WAREHOUSE_TEST_DATABASE_URL = $env:CARPOT_LOCAL_WAREHOUSE_TEST_URL
$env:WAREHOUSE_DATABASE_URL = $env:WAREHOUSE_TEST_DATABASE_URL
$env:CARPOT_BILLING_TEST_DSN = $env:CARPOT_LOCAL_BILLING_TEST_DSN
$env:PYTHONPATH = "$RepoRoot;$RepoRoot\warehouse\backend"
Set-Location (Join-Path $RepoRoot 'warehouse\backend')
& $TestPython -m pytest -q tests/test_receipt_category_chain.py tests/test_plan_source_position.py tests/test_paid_vin_offer.py tests/test_unified_catalogue.py
if ($LASTEXITCODE -ne 0) { throw 'Targeted tests failed' }
& $TestPython -m pytest tests unit_tests -q --tb=short
if ($LASTEXITCODE -ne 0) { throw 'Full backend tests failed' }
```

### Catalogue, frontend, Browser, Billing і CRM

| Перевірка | Команди і середовище |
| --- | --- |
| Catalogue | У корені встановити `python -m pip install -r catalogue/requirements.txt pytest httpx`. Далі з `catalogue` запустити `python -m pytest -q --rootdir=. tests`. Для перевірки live endpoint використовувати розгорнутий SHA і read-only обліковий запис. [Catalogue CI](../../.github/workflows/warehouse-assembly-split-pr5.yml) |
| Frontend | З `warehouse/frontend` виконати `npm ci`, `node --test tests/bulk-dismantling-unit.mjs tests/price-reference-policy-unit.mjs` і `npm run build`. У PowerShell 5.1 за необхідності викликайте `npm.cmd` і `npx.cmd`. `npm run build` включає prebuild tests. [package.json](../../warehouse/frontend/package.json) |
| Ізольований browser smoke | У `warehouse/backend` на локальній тестовій БД виконати `python -m alembic upgrade head` і `python -m uvicorn app.main:app --host 127.0.0.1 --port 8010`. В окремій консолі з frontend запустити `npm run dev -- --port 5173 --strictPort`, далі `npx playwright install chromium` і `npm run test:e2e` з `WAREHOUSE_E2E=1`. Linux `export WAREHOUSE_E2E=1`, PowerShell `$env:WAREHOUSE_E2E = '1'`. Шлях браузера можна задати `WAREHOUSE_CHROMIUM_PATH`. Браузер перевіряє desktop та iPhone. [Browser runner](../../warehouse/frontend/tests/browser-check.mjs) |
| Billing gate | З кореня `python -m pip install -r bot/billing/requirements-test.txt`, `python -m bot.billing.run_fixture_tests`. Далі CI перевіряє image, JUnit full Warehouse, Chromium/WebKit, синтетичний двосервісний checkout та інтегрований stock → checkout. Справжній LiqPay sandbox має окремі callback і перевірку entitlement. [Gate](../../.github/workflows/carpot-billing-phase2.yml) · [Sandbox](../billing/referrals-sandbox.md) |
| CRM | Використати окрему DB та міграції `control_center_migrations`. Повторити staff, projection, finance і browser jobs з окремого workflow. Viewer і фінансові grants перевіряються різними ролями. [CRM CI](../../.github/workflows/control-center.yml) · [Preview](../control-center/ISOLATED_PREVIEW.md) |

## Staging deploy за точним SHA

1. Звірити project/environment/service IDs, source, build root, Dockerfile та start command. Warehouse API використовував корінь `/`, `warehouse/deploy/railway/backend-global.Dockerfile` та `python -m app.staging`. UI використовував `/warehouse` і `deploy/railway/frontend.Dockerfile`. `services.json` є історичним шаблоном з іншими назвами й root backend. [Поточний інвентар](CARPOT_CURRENT_STATE.md) · [Railway deploy files](../../warehouse/deploy/railway)
2. Записати активні SHA обох сервісів, Deployment IDs, попередній успішний SHA та доступність rollback. Перевірити `python -m alembic heads` і schema compatibility. Історичний head staging-кандидата `a20261201001` слід звірити з кодом і SQL при доступі. Перевірити єдиного власника rollout та сумісність міграцій із попередньою версією. [Міграції](../../warehouse/backend/alembic)
3. У межах погодженого деплою використати Railway GitHub deployment для вказаного commit, окремо звіряючи backend і frontend. Зафіксувати статус успішного deploy, фактичний SHA, deployment ID, журнали міграції та сумісність API. Статус гілки не замінює цього доказу. Якщо CLI не авторизований, дозволено погоджений браузерний login або Railway connector для метаданих. Для БД використати окремо дозволений приватний доступ. [Railway project](https://railway.com/project/ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d)
4. Перевірити обидва `/health`, `/vehicles`, авторизовані `/api/v1/dismantling/readiness` і контрольний шлях. `401` без cookie підтверджує межу автентифікації. Для Catalogue окремо перевірити `/health` і read-only граф/артикули у правильному namespace, для worker — логи jobs, для CRM — health/staff/audit, для Billing — sandbox identity і callback. [Інвентар](CARPOT_CURRENT_STATE.md)

### Linux smoke

```bash
curl -fSs --max-time 15 https://telegram-bot-warehouse-staging.up.railway.app/health
curl -fSs --max-time 15 https://confident-sparkle-warehouse-staging.up.railway.app/health
curl -fSs --max-time 15 -o /dev/null https://confident-sparkle-warehouse-staging.up.railway.app/vehicles
curl -fSs --max-time 15 https://catalogue-api-catalogue-staging.up.railway.app/health
```

### PowerShell 5.1 smoke

```powershell
$SmokeUrls = @(
  'https://telegram-bot-warehouse-staging.up.railway.app/health',
  'https://confident-sparkle-warehouse-staging.up.railway.app/health',
  'https://confident-sparkle-warehouse-staging.up.railway.app/vehicles',
  'https://catalogue-api-catalogue-staging.up.railway.app/health'
)
foreach ($Url in $SmokeUrls) {
  $Response = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 15
  if ($Response.StatusCode -ne 200) { throw "Unexpected status for $Url" }
  "$($Response.StatusCode) $Url"
}
```

## Повторне функціональне приймання

1. Перед складською транзакцією перевірити, що контрольний донор, акаунт і середовище збігаються з baseline. Через read-only транзакцію, наприклад `BEGIN READ ONLY`, зробити вузький знімок `vehicles`, `dismantling_items`, `categories`, `parts` та `operations`. Використати tenant-scoped запити й завершити `ROLLBACK`. Зафіксувати baseline кількості, цін, категорій, audit і diagnostics. [Моделі](../../warehouse/backend/app/models/__init__.py)
2. В авторизованому Warehouse перевірити VIN і фактичну модифікацію, план, вибір та попередній підсумок. Зберегти доказ API й UI без токенів. Виконати дозволений контрольний receipt для змонтованих/наявних деталей із підтвердженою кількістю, спочатку на малій вибірці. Перевірити стару пряму категорію, звичайну підкатегорію та справді заблокований рядок.
3. Звірити одержані картки, наявність артикулів і provenance OEM, price hints та встановлену користувачем ціну продажу. Повторити незмінений request key для доказу ідемпотентності й перевірити відмову за застарілого preview. Для bulk понад 100 рядків зафіксувати результат кожної порції. У мобільному та десктопі перевірити операційні повідомлення та залишок вибірки. [API v3](../../warehouse/backend/app/api/dismantling_v3.py) · [Bulk](../../warehouse/frontend/src/bulkDismantling.ts)
4. Записати фактичні SHA, test/fixture vs staging, статус кожного перевіреного сценарію, IDs контрольних операцій, before/after та блокери. Успішний CI й smoke не замінюють цієї перевірки. [Шаблон попередньої контрольної точки](../CARPOT_VIN_ORACLE_MASTER_ALETO_STABILIZATION_CHECKPOINT.md)

## Відкат

При збої зафіксувати SHA, deployment IDs, health, симптом і причину. Спочатку визначити шар збою. Для Railway app повернути обидва Warehouse сервіси до сумісної known-good пари через доступний rollback або дозволений повторний deploy за SHA. Для Catalogue, CRM, worker або Billing перевірити окремі залежності та схему. Для Oracle Linux перед планом повернення коду/образу перевірити `systemctl status carpot-aleto-parser carpot-aleto-control`, журнали й копію SQLite за [runbook](../../warehouse/deploy/oracle/README.md).

Відкат бінарника не виконує downgrade БД. Переконатися, що старий код підтримує нову схему й актуальні записи. Відновлення backup, зміни схеми, production і будь-які дії з даними користувачів потребують прямого дозволу власника. Після повернення повторити smoke і функціональну перевірку. [Rollback IDs](CARPOT_CURRENT_STATE.md) · [Правила](CARPOT_AI_DEVELOPER_RULES.md)
