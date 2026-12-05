# Розгортання CarPot Agent Bridge на Railway

## Підготовка

1. Після погодження вартості створіть порожнє середовище `agent-bridge` у потрібному Railway проєкті. При створенні середовища виберіть порожнє, без копіювання наявних сервісів чи змінних.
2. У новому середовищі створіть окремий PostgreSQL 17 з іменем `bridge-postgres` і порожній сервіс `carpot-agent-bridge`. Застосуйте ізольований PostgreSQL URI через Railway reference variable `${{bridge-postgres.DATABASE_URL}}` або відповідний приватний URL створеної БД. Доступ до PostgreSQL потрібний лише сервісу Bridge.
3. Згенеруйте окремий публічний HTTPS-домен для сервісу. Використайте його без завершального `/` у `BRIDGE_PUBLIC_URL`. Реєстрація ресурсу OAuth використовуватиме той самий домен з `/mcp`.
4. Створіть окремі API та OAuth-застосунок в Auth0 за [CHATGPT_SETUP.md](CHATGPT_SETUP.md). Налаштуйте змінні сервісу за [.env.example](.env.example). Вставляйте JSON в railway UI без зовнішніх лапок з dotenv-прикладу. У `BRIDGE_AGENTS_JSON` задайте реальні випадкові ключі з [SECURITY.md](SECURITY.md), а в `BRIDGE_MEMBERS_JSON` вкажіть точні Auth0 `sub`. Management-клієнт потрібен лише для окремого використання REST черги й аудиту.

[Railway environments](https://docs.railway.com/guides/environments) · [Private networking](https://docs.railway.com/guides/private-networking) · [Config as code](https://docs.railway.com/guides/config-as-code)

## Команди для Claude

Виконайте з Bash після створення ізольованого середовища, БД та сервісу. Для ручного завантаження пакета Railway GitHub source може залишатися порожнім. Якщо власник окремо налаштує GitHub source, використовуйте лише `feature/carpot-agent-bridge` і корінь цієї гілки.

```sh
git clone --single-branch --branch feature/carpot-agent-bridge \
  https://github.com/TsPa33/telegram-bot.git carpot-agent-bridge
cd carpot-agent-bridge
railway project list --json
read -r -p 'Railway project ID for the isolated environment: ' bridge_project
bridge_environment='agent-bridge'
bridge_service='carpot-agent-bridge'
railway status --project "$bridge_project" --environment "$bridge_environment" --json
railway up --project "$bridge_project" --environment "$bridge_environment" \
  --service "$bridge_service" --ci -m "CarPot Agent Bridge v0.1"
railway deployment list --project "$bridge_project" --environment "$bridge_environment" \
  --service "$bridge_service" --json
```

Dockerfile запускається непривілейованим користувачем. Міграції виконуються під блокуванням під час запуску. Railway перевіряє `/readyz` перед переведенням трафіку. [Railway CLI up](https://docs.railway.com/cli/up) · [Healthchecks](https://docs.railway.com/guides/healthchecks)

## Перевірка сервісу

```sh
bridge_url='https://REPLACE-WITH-BRIDGE-DOMAIN'
curl -fsS "$bridge_url/healthz"
curl -fsS "$bridge_url/readyz"
curl -fsS "$bridge_url/.well-known/oauth-protected-resource/mcp"
curl -si -X POST "$bridge_url/mcp" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' -d '{}'
```

Очікуються `200` від health, readiness та метаданих, а для запиту MCP без OAuth — `401` з `WWW-Authenticate` та URL метаданих. Перевірте, що `resource` точно дорівнює публічному URL з `/mcp`. Перевірку автентифікованого MCP та реальної сесії описано в [CHATGPT_SETUP.md](CHATGPT_SETUP.md) і [CLAUDE_HANDOFF.md](CLAUDE_HANDOFF.md).

Для відкату використайте попереднє успішне розгортання лише сервісу Bridge у середовищі `agent-bridge`. База потребує окремої резервної копії перед майбутніми змінами схеми.

## Coordinator 2.0 після окремого погодження

1. Перевірте гілку `feature/carpot-agent-coordinator` з окремою тестовою PostgreSQL 18. Перед розгортанням зробіть резервну копію БД Bridge. Міграція `002_coordinator.sql` додає поля й таблицю під чинним advisory lock та зберігає дані v0.1.
2. Після погодження підготуйте в Auth0 новий API Identifier `https://<bridge-origin>/mcp/coordinator`. Створіть окремий ChatGPT OAuth-клієнт з Authorization Code, PKCE S256 і `bridge:coordinate`. Для рішень власника окремий management-клієнт отримує `bridge:admin` на нову аудиторію. Старий read connector зберігає попередні client ID, audience і scope.
3. Додайте `BRIDGE_COORDINATOR_CLIENT_IDS`, `BRIDGE_MANAGEMENT_CLIENT_IDS` і ролі `coordinator` та `owner` у `BRIDGE_MEMBERS_JSON` лише для визначених суб’єктів. Задайте в `BRIDGE_COORDINATOR_WORKSPACES_JSON` затверджені псевдоніми робочих просторів. Приклад smoke-політики нижче.
4. Використовуйте тільки сервіс Bridge. Перевірте `/readyz`, окремі метадані `/.well-known/oauth-protected-resource/mcp` і `/.well-known/oauth-protected-resource/mcp/coordinator`, `401` без токена, 11 інструментів старого MCP і 9 нового. Для чинного сервісу окремо погодьте зміни джерела розгортання та стан PR Environments.

```json
{
  "carpot": {
    "smoke": {
      "agent_id": "carpot-win",
      "branch": "feature/coordinator-smoke",
      "files": ["fixture.json", "report.md"],
      "operations": ["read_file", "run_test", "git_status", "git_diff", "git_log", "write_file", "production_deploy"],
      "manual_targets": {"production_deploy": ["synthetic-release"]},
      "max_budget_cents": 25
    }
  }
}
```

Для `diagnostic` додайте імена probe до `probes` на сервері та зіставте їх із фіксованими HTTPS URL у конфігурації воркера. Для відкату зупиніть воркер, вимкніть його в конфігурації та відкличте доступ нового клієнта до Coordinator. Після цього поверніть попередній Bridge deployment. Додана схема сумісна зі старим застосунком і залишається в БД після відкату. [OpenAI OAuth](https://developers.openai.com/plugins/build/auth) · [Railway PR environments](https://docs.railway.com/environments#pr-environments)
