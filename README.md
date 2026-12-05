# CarPot Agent Bridge v2.0

Ізольований канал телеметрії від Claude Code на Windows до ChatGPT. FastAPI приймає підписані події, PostgreSQL зберігає їх, а MCP надає 11 read-only інструментів для аудиту. Локальний агент виходить на сервер через HTTPS та буферизує очищені події в SQLite.

| Потрібно | Документ |
| --- | --- |
| Розгорнути сервіс і окрему базу | [DEPLOYMENT.md](DEPLOYMENT.md) |
| Встановити агент і перевірити Claude на Windows | [CLAUDE_HANDOFF.md](CLAUDE_HANDOFF.md) |
| Підключити ChatGPT | [CHATGPT_SETUP.md](CHATGPT_SETUP.md) |
| API, статуси, модель даних і черга | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Авторизація, конфіденційність і ротація | [SECURITY.md](SECURITY.md) |
| Стан приймання і наступні перевірки | [CHECKPOINT.md](CHECKPOINT.md) |

## Локальні тести

Потрібні Python 3.11+ і окремий тестовий PostgreSQL 18. Тестовий користувач створює й видаляє тимчасові БД з випадковими іменами. Запустіть приклад нижче в Bash в ізольованому середовищі.

```sh
docker run -d --rm --name carpot-bridge-test-db \
  -e POSTGRES_PASSWORD=local-synthetic-only -e POSTGRES_DB=bridge_test \
  -p 127.0.0.1:55432:5432 postgres:18-alpine
python -m venv .venv
.venv/bin/python -m pip install '.[server,test,coordinator]'
docker exec carpot-bridge-test-db pg_isready
BRIDGE_TEST_DATABASE_URL=postgresql://postgres:local-synthetic-only@127.0.0.1:55432/bridge_test \
  .venv/bin/python -m pytest -q
docker stop carpot-bridge-test-db
```

Без `BRIDGE_TEST_DATABASE_URL` виконуються локальні тести, а тести PostgreSQL пропускаються. Синтетичні hooks і OAuth JWT не потребують запитів до платних моделей.

## Coordinator 2.0

Окремий MCP endpoint, чинна черга та керований Claude SDK worker описані в [COORDINATOR.md](COORDINATOR.md). Для повного набору тестів встановіть `.[server,test,coordinator]` і використайте тестову PostgreSQL 18. SDK smoke використовує локальний синтетичний провайдер.
