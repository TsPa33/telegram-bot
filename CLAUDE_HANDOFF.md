# Передача Claude Code

Ціль — встановити міст у `C:\CarPot\agent-bridge` під тим самим Windows користувачем, який запускає Claude Code. Потрібні Git, Python 3.11+ із `py.exe`, Windows PowerShell 5.1 і актуальний Claude Code з exec-form hooks та `onFailure: "continue"`. Серверні значення, окремий HMAC ключ і доступ до Auth0 потрібні з [DEPLOYMENT.md](DEPLOYMENT.md).

## 1. Встановлення Local Agent

Запустіть ці команди у Windows PowerShell 5.1.

```powershell
git clone --single-branch --branch feature/carpot-agent-bridge https://github.com/TsPa33/telegram-bot.git C:\CarPot\agent-bridge
Set-Location C:\CarPot\agent-bridge
claude --version
.\windows\Install-Agent.ps1
$bridgeConfig = Join-Path $env:LOCALAPPDATA 'CarPot\AgentBridge\config.json'
notepad.exe $bridgeConfig
```

У конфігурації вкажіть HTTPS origin Railway без завершального `/`, `project` і `agent_id` зі змінних сервісу та точні абсолютні робочі корені. Для першої перевірки можна створити `C:\CarPot\agent-bridge\smoke` і вказати лише цю директорію в `roots`. Для змістовного SHA вкажіть шлях до встановленого Git у `git_executable` і використовуйте Git-репозиторій як відповідний корінь. `allowed_files` залиште порожнім або заповніть тими самими перевіреними шляхами від кореня, що задані для цього агента на сервері.

```powershell
.\windows\Install-Agent.ps1 -SetKey
.\windows\Start-Agent.ps1
.\windows\Get-AgentStatus.ps1
```

Введіть лише ключ Bridge у захищеному prompt. Стан `connected: true` і `last_heartbeat_at` мають з’явитися після реєстрації та успішного heartbeat. Для автозапуску під час входу під цим Windows користувачем використайте `.\windows\Install-Agent.ps1 -AutoStart`. Після перевстановлення запустіть агент командою Start-Agent або під час наступного входу в обліковий запис.

## 2. Додавання hooks для майбутньої сесії

Виконайте крок для тестової директорії або після штатного завершення чинної роботи Claude в цільовому корені. Для перенесення smoke-конфігурації спочатку перевірте `roots` у локальному `config.json`.

```powershell
Set-Location C:\CarPot\agent-bridge
$bridgeProjectRoot = 'C:\CarPot'
.\windows\Install-Agent.ps1 -ProjectRoot $bridgeProjectRoot
.\windows\Start-Agent.ps1
Set-Location $bridgeProjectRoot
claude
```

Інсталятор додає свої обробники до `.claude\settings.local.json` заданого кореня. Перед записом чинного файлу створює копію під `%LOCALAPPDATA%\CarPot\AgentBridge\backups`. Якщо Claude запитує довіру до робочої директорії, власник перевіряє шляхи в `/hooks` і підтверджує штатним способом. Не додавайте ці hooks у глобальні налаштування. Для нового дозволеного worktree задайте його окремий корінь і встановіть hooks у ньому.

## 3. Перевірка живої сесії

1. У новому Claude виконайте `/hooks` і перевірте, що видно CarPot observers. До першого промпту `list_sessions(project=carpot)` має показати нову сесію після доставки `session_start`.
2. Розпочніть заплановану дозволену задачу або один короткий тестовий хід. Під час виконання викличте `get_current_task` і `get_task_progress`. Якщо з’явиться дозвіл, обробіть його вручну у Claude.
3. Після відповіді перевірте `get_latest_report`. Якщо Claude виконав точний підтримуваний тестовий виклик, перевірте `get_test_results`. Якщо він відредагував файл із двох списків дозволу, перевірте `get_changed_files`.
4. Завершіть лише тестову сесію командою `/exit`. Перевірте подію `session_end` і незалежні поля сесії та процесу. `process_status=unknown` можливий для інсталяцій Claude без спостережуваного `claude.exe`.
5. Якщо звіт містить SHA, звірте його через GitHub і перевірте потрібні CI та Railway deployment через чинні MCP. Порівняйте час `received_at` з `occurred_at` для оцінки затримки.

```powershell
Set-Location C:\CarPot\agent-bridge
.\windows\Get-AgentStatus.ps1
.\windows\Stop-Agent.ps1
# Демонтаж у зручний час
.\windows\Uninstall-Agent.ps1
```

Демонтаж видаляє зареєстровані hooks Bridge, scheduled task і локальне віртуальне середовище Bridge. Черга, резервні копії, конфігурація та захищений ключ залишаються в директорії користувача. [Механізм Claude Code Hooks](https://code.claude.com/docs/en/hooks)
