# Архітектура

```mermaid
flowchart LR
    Claude[Claude Code hooks] -->|JSON через stdin| Filter[Windows Local Agent]
    Filter -->|Очищені події| SQLite[(SQLite)]
    SQLite -->|HTTPS та HMAC| API[FastAPI]
    API --> PG[(Окремий PostgreSQL)]
    ChatGPT -->|OAuth та Streamable HTTP| MCP[Read-only MCP]
    MCP --> PG
    Coordinator[Координатор] -->|Окремий OAuth клієнт| Queue[REST черга]
    Queue --> PG
```

## Телеметрія

Windows записує до черги короткі факти з `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `Stop`, `StopFailure`, `PermissionRequest`, `PermissionDenied`, `PostToolUse`, `PostToolUseFailure`, `TaskCreated` та `TaskCompleted`. Hook-команди працюють у exec-формі з фіксованими аргументами, завершуються без рішень щодо дозволів і виконують локальний запис без мережі. Лише `Stop` опційно зчитує SHA коміту через фіксований виклик довіреного Git. [Claude Code hooks](https://code.claude.com/docs/en/hooks)

Поле `transcript_path` Claude вказує на локальний JSONL, де можуть бути промпти, відповіді та результати інструментів. Bridge використовує документовані поля hooks і відкидає шлях до JSONL. Немає імпорту старих транскриптів та доступу до їх вмісту. Ідентифікатор Claude перетворюється на стабільний UUID у межах агента. За дозволеними інструментами редагування передаються лише шляхи з точного списку, решта подій несуть категорію інструмента. Розпізнаються точні команди `pytest`, `python -m pytest`, `py -m pytest`, `npm test`, `pnpm test`, `npm run lint`. Висновок про тест ґрунтується на hook успіху або помилки команди. [Формат hook input](https://code.claude.com/docs/en/hooks#common-input-fields)

## Статуси

| Поле | Джерело і значення |
| --- | --- |
| `agent_status` | `online` за свіжого heartbeat, `offline` після таймауту, `unknown` до першого heartbeat |
| `process_status` | `alive`, `exited` або `unknown` за свіжим спостереженням Windows для відомого батьківського `claude.exe`. У звіті присутній час спостереження. |
| `observed_session_state` | `started`, `ended`, `unknown` за останньою lifecycle подією. Автокомпакція не скидає статус. |
| `task_status` | `idle` після старту чи відновлення, `running` за початком ходу або активністю інструмента, `waiting_for_approval` за запитом, `blocked` за відмовою, `completed` за Stop, `failed` за StopFailure, `unknown` без відповідної події. |

Тут `task_status` описує спостереження за ходом Claude. Запит дозволу може бути вже вирішений, якщо hook результату ще не надійшов. `PermissionDenied` охоплює відмови в auto mode, а `task_completion_requested` фіксує початок позначення підзадачі виконаною. `completed` означає отриманий Stop. Приймання завдання, публікацію коміту, CI та розгортання перевіряють окремо. Завершення сесії або втрата зв’язку не завершують задачу автоматично. [Семантика подій Claude Code](https://code.claude.com/docs/en/hooks#hook-events)

## Поверхні API

- `POST /v1/agent/register` реєструє прив’язаний до проєкту ідентифікатор. `POST /v1/agent/heartbeat` підтверджує доступність збирача і лічильники черги. `POST /v1/agent/events` приймає пачки до 50 записів і повертає кількість прийнятих та вже відомих UUID.
- `GET /healthz` перевіряє процес API, `GET /readyz` перевіряє PostgreSQL і міграції. MCP працює на `/mcp`.
- `get_agent_status`, `list_sessions`, `get_current_task`, `get_task_progress` повертають стан збирача, сесії й спостережені віхи. За відсутності фільтра пріоритет має найсвіжіша сесія без спостереженого завершення.
- `get_recent_events`, `get_changed_files`, `get_test_results`, `get_blockers` повертають історію з курсором `next_before`. `list_sessions` використовує власний `next_cursor`.
- `get_latest_report` формує звіт за останнім Stop або StopFailure з максимум 20 свідченнями кожного виду. `get_project_checkpoint` повертає спостережений локальний SHA. `get_system_health` перевіряє сховище та доступність збирачів.
- Відповіді MCP містять `as_of`, `project` і джерело даних. Для порожніх результатів повертаються `null` або порожній список. `occurred_at` фіксує час спостереження, `received_at` час надходження. Події в історії впорядковано за прийманням, а стан розраховано за часом спостереження.

## Черга координатора

Усі маршрути мають префікс `/v1/projects/{project}`.

| Метод і шлях | JSON або параметри |
| --- | --- |
| `POST /tasks` · create_task | `{"task_id":"<uuid>","title":"Review changes"}` |
| `GET /tasks` · get_task_queue | `after`, `limit` |
| `POST /tasks/{task_id}/instructions` · append_task_instruction | `{"action_id":"<uuid>","instruction":"Review the specified commit"}` |
| `POST /tasks/{task_id}/review` · request_review | `{"action_id":"<uuid>"}` |
| `POST /tasks/{task_id}/pause` · request_pause | `{"action_id":"<uuid>"}` |
| `POST /tasks/{task_id}/resume` · request_resume | `{"action_id":"<uuid>"}` |
| `GET /tasks/{task_id}/actions` | `after`, `limit` |
| `GET /audit` · owner | `before`, `limit` |

Черга зберігає записи координатора з ідемпотентними UUID. Дії записуються як наміри, а виконавець черги вимкнений. Ідентичність проєкту встановлюється з облікових даних та перевіряється для кожного запиту.

## Досліджені способи майбутньої передачі завдань

Claude підтримує `claude -p`, структурований та потоковий JSON, а також Agent SDK для Python і TypeScript. CLI підтримує новий запуск, `--resume <session-id>` для конкретної сесії й `--continue` для останньої сесії у директорії. Ці механізми можна використати у майбутньому для окремого запуску після явного підтвердження оператора. Обробка дозволів залишається в Claude, а доступ і витрати залежать від умов обраного способу автентифікації. [Programmatic Claude Code](https://code.claude.com/docs/en/headless) · [CLI reference](https://code.claude.com/docs/en/cli-reference)
