# Checkpoint Coordinator 2.0

| Артефакт | Значення |
| --- | --- |
| Репозиторій | `TsPa33/telegram-bot` |
| Гілка Coordinator | `feature/carpot-agent-coordinator` |
| Базова ревізія з виправленнями Windows | `4fa281ff11f96040e7cc180c37b548d03e9a7e33` |
| Чинний сервер на час перевірки | `7ba2c75819e5ee46847f3920008bcbcc38b0524e` |
| Ревізія цього пакета | `git rev-parse HEAD` у checkout Coordinator. Посилання на коміт надано у фінальному звіті. |

## Підтверджені перевірки

- **25 тестів пройшли** в Python 3.12 з окремою PostgreSQL 18. Перевірено 11 read-only інструментів, 9 coordinator інструментів, неприпустимі OAuth client/scope/audience/role, міжпроєктну ізоляцію, оновлення зі схеми v0.1, паралельний claim, повторну доставку, скасування, строк lease, пізній результат, точний одноразовий дозвіл і owner gate.
- Тест воркера провів синтетичне завдання з MCP через HMAC bridge, фактично перевірив JSON, отримав дозвіл на файл і передав результат назад у MCP. Окремі тести підтвердили блокування дії при відмові мережі, зміні дозволених байтів та за наявності локального guard.
- Справжній Claude CLI з Agent SDK 0.2.190 використав локальний синтетичний HTTP провайдер. Перевірено виклик дозволеного інструмента, структуроване завершення і відсутність Bash серед доступних інструментів. Платний API не використовувався.
- Docker-образ запустився з UID 65532. Перевірено `/readyz` і обидва документи OAuth resource metadata. Статичний PowerShell 7.4 parser прийняв усі сім скриптів. Тестовий клієнт повідомив одну deprecation warning у залежності Starlette.
- Railway та Auth0 лишилися без змін. Гілка опублікована для огляду коду. PR відкладено за вказівкою власника.

## Незалежний аудит у ChatGPT

1. Через GitHub підключення відкрийте `feature/carpot-agent-coordinator`, звірте її head із SHA фінального звіту і порівняйте з базовим SHA вище. Перевірте `002_coordinator.sql`, `bridge_server/coordinator.py`, `bridge_server/auth.py` і `carpot_local/coordinator_worker.py`. Аудит GitHub підтверджує вміст гілки. Тестовий звіт перевіряється повторним запуском за [README.md](README.md).
2. Через Railway підключення звірте deployment чинного Bridge та гілку джерела. Через діючий CarPot Agent Bridge MCP запитайте `get_system_health(project="carpot")` або `list_sessions(project="carpot")` для звичайної перевірки моніторингу. Успішний запит у v0.1 підтверджує чинний моніторинг.
3. Для приймання Coordinator потрібні окремо погоджене розгортання й OAuth, затверджені workspace/ключ/бюджет і нова сесія керованого воркера у Windows PowerShell 5.1. Використовуйте [DEPLOYMENT.md](DEPLOYMENT.md) та [CLAUDE_HANDOFF.md](CLAUDE_HANDOFF.md). Межі можливостей і підтверджені механізми Claude наведено в [COORDINATOR.md](COORDINATOR.md).

---

# Checkpoint v0.1

Пакет розроблено в ізольованій гілці `feature/carpot-agent-bridge` репозиторію `TsPa33/telegram-bot`. Гілка містить лише файли Bridge, бо GitHub інтеграція відхилила створення окремого репозиторію. Виконайте `git rev-parse HEAD` у цьому checkout, щоб зафіксувати точний SHA пакета.

## Реалізація

| Пріоритет | Готові компоненти |
| --- | --- |
| P0 | FastAPI, PostgreSQL, міграція, OAuth, HMAC, аудит і 11 read-only MCP інструментів |
| P1 | Claude Code hooks, Windows Local Agent, PowerShell інсталятор, DPAPI, SQLite-черга та heartbeat |
| P2 | Автоматизовані тести, Dockerfile, Railway config і handoff для власника та Claude |
| P3 | REST черга координатора з ідемпотентними діями і роллю власника для аудиту |

## Локальна перевірка

14 автоматизованих тестів пройшли з PostgreSQL 17. Перевірено паралельні сесії та приймання дублікатів, heartbeat, часові вікна HMAC і retention, відмови OAuth, розмежування проєктів, фільтрацію синтетичного вмісту JSONL, резервне копіювання налаштувань і відсутність командних інструментів у MCP. Окремий тест подає синтетичний payload до локального hook процесу, запускає збирач під час недоступності сервера, відновлює HTTP-з’єднання й читає звіт через MCP SDK.

Docker-образ запустився з UID 65532. На окремій тестовій БД перевірено `/healthz`, `/readyz`, OAuth resource metadata та `401` від MCP без токена. Для Docker build у Codex Cloud використано CA проксі через тимчасовий BuildKit secret.

Статичний парсер PowerShell 7.4 прийняв шість `.ps1` файлів. Запуск під Windows PowerShell 5.1, Task Scheduler і DPAPI потребує перевірки на цільовому Windows.

## Приймання

1. Після погодження витрат власником створити окреме середовище, сервіс і PostgreSQL за [DEPLOYMENT.md](DEPLOYMENT.md).
2. Підготувати новий Auth0 API та застосунок і перевірити OAuth discovery, редирект та доступ до `get_system_health` з ChatGPT за [CHATGPT_SETUP.md](CHATGPT_SETUP.md).
3. Під’єднати Windows агент і перевірити нову сесію за [CLAUDE_HANDOFF.md](CLAUDE_HANDOFF.md). Звірити локальний SHA, опублікований коміт, CI та Railway deployment через відповідні конектори.

Railway production і активна сесія Claude не брали участі в розробці та перевірках. Ізольоване розгортання й OAuth у цьому пакеті описано як кроки живого приймання.

## Розгортання 2026-12-05

| Що | Стан |
| --- | --- |
| Railway | проєкт CarPot Agent Bridge, середовище `agent-bridge`, сервіс `carpot-agent-bridge`. Deployment `a42ddc70-c801-4d68-9eba-5e5ee6cf68ec` SUCCESS із коміту `7ba2c75819e5ee46847f3920008bcbcc38b0524e`. Healthcheck `/readyz` пройшов. |
| PostgreSQL 18 | міграції виконано під advisory lock до старту застосунку. `/readyz` перевіряє з'єднання з БД. |
| API | `/healthz` 200, `/readyz` 200, `/.well-known/oauth-protected-resource/mcp` 200 (`resource` точно дорівнює `/mcp`, issuer Auth0, scope `bridge:read`). `POST /mcp` без токена дає 401 з `WWW-Authenticate` і URL метаданих. Недійсний токен дає 401, непідписаний запит агента теж 401. |
| Auth0 | tenant `dev-s0r50f266n8esy55`. API «CarPot Agent Bridge API» з identifier `https://carpot-agent-bridge-agent-bridge.up.railway.app/mcp`, RS256, `bridge:read`, offline access. Застосунок «CarPot Agent Bridge ChatGPT», Client ID `qHNGqG5nNhDwhZNEr3QXl76zamqFhn5i`: публічний клієнт (`none`), Authorization Code + PKCE S256 + refresh token з ротацією, callback `https://chatgpt.com/connector_platform_oauth_redirect`. Resource Parameter Compatibility Profile у tenant уже був увімкнений, тож загальні налаштування не змінювалися, і Oracle MCP не зачеплено. |
| Змінні | `BRIDGE_OAUTH_ISSUER`, `BRIDGE_READ_CLIENT_IDS`, `BRIDGE_MEMBERS_JSON` (два облікові записи власника, роль `reader` у `carpot`). `BRIDGE_AGENTS_JSON` (агент `carpot-win`, проєкт `carpot`, `files: []`) записав скрипт власника `C:\CarPot\agent-bridge-owner\Set-AgentBridgeKey.ps1`, ключ лише через stdin і DPAPI. |
| Windows Local Agent | встановлено в `C:\CarPot\agent-bridge\.venv`. Стан і черга лежать у `%LOCALAPPDATA%\CarPot\AgentBridge`. `running: true`, `connected: true`, heartbeat кожні 20 с, втрат 0. Автозапуск (`-AutoStart`) не вмикався. |
| Hooks | лише в ізольованому корені `C:\CarPot\agent-bridge-smoke` (окремий git-репозиторій), у `.claude\settings.local.json`. Глобальні налаштування Claude й робочі каталоги CarPot не змінено. |
| Smoke test | Справжня сесія `claude -p` у smoke-корені створила файл і завершилася. Агент доставив події 4 пакетами (`POST /v1/agent/events` 200), черга спорожніла, втрат 0. Процес `claude.exe` сесії зафіксовано як свідка. Читання через MCP потребує OAuth користувача й перевіряється підключенням ChatGPT. |

Виправлення Windows PowerShell 5.1 у цьому чекпоінті (`windows/Common.ps1`, `windows/Install-Agent.ps1`):
- нативні програми запускаються через `Invoke-Native`. Рядок stderr (наприклад, повідомлення pip) більше не зупиняє скрипт при перенаправленому виводі, успіх визначає лише код виходу;
- Windows PowerShell 5.1 видаляв вкладені подвійні лапки в `find_spec("carpot_local")`, тому перевірка наявного встановлення завжди падала. Тепер у виразі одинарні лапки;
- pip запускається з `--disable-pip-version-check --quiet`.

Відкат: redeploy попереднього успішного розгортання лише сервісу `carpot-agent-bridge`. Локально: `Stop-Agent.ps1`, потім `Uninstall-Agent.ps1` (прибирає hooks зі smoke-кореня).

## Підключення робочих директорій CarPot (наступні сесії)

Не застосовано: Claude перечитує hooks зі `settings.local.json` на льоту, тому зміна в `C:\CarPot` зачепила б активну сесію. Виконати після її штатного завершення.

1. Додати корінь у `%LOCALAPPDATA%\CarPot\AgentBridge\config.json`: `"roots": ["C:\CarPot\agent-bridge-smoke", "C:\CarPot"]`. Сесії Claude стартують у `C:\CarPot`, але `C:\CarPot` не git-репозиторій, тому `commit` у звітах буде порожнім. Щоб звіти мали SHA, запускайте Claude в окремому клоні (наприклад `C:\CarPot\claude-workspace`) і додайте його як окремий корінь.
2. `Set-Location C:\CarPot\agent-bridge; .\windows\Install-Agent.ps1 -ProjectRoot C:\CarPot; .\windows\Start-Agent.ps1`. Інсталятор зберігає копію наявного `C:\CarPot\.claude\settings.local.json` у `%LOCALAPPDATA%\CarPot\AgentBridge\backups` і лише додає обробники. Захисний хук `guard.py` у `.claude\settings.json` не змінюється.
3. Нова сесія `claude` у `C:\CarPot`, потім `/hooks`: переконатися, що обробники CarPot є поруч із guard.
4. За бажання автозапуск: `.\windows\Install-Agent.ps1 -AutoStart`.

Перша версія лише читає: MCP не має командних інструментів, і автоматичне виконання завдань не вмикалося.
