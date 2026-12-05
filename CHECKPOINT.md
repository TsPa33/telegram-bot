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
