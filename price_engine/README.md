# CarPot Price Engine 1.0

Незалежний пошук ринкового орієнтира ціни для однієї вживаної деталі. Не змінює Warehouse, його БД та ціни продажу.

```
клієнт ── HTTPS ──> черга (server.py) <── вихідний HTTPS ── Price Worker на Windows
                                                             ├─ накопичені бази Catalogue Studio (лише читання)
                                                             ├─ власний кеш
                                                             └─ чинний парсер Aleto (лише якщо дозволено)
```

Контракт: `docs/CARPOT_PRICE_REFERENCE_V1.md`. Стан і результати: `docs/CARPOT_PRICE_ENGINE_CHECKPOINT.md`.

## Перевірка на одному комп'ютері

Потрібні Windows і Python 3.11 або 3.12. У PowerShell, з каталогу репозиторію:

```powershell
powershell -ExecutionPolicy Bypass -File price_engine\Start-PriceWorker.ps1 -LocalTest
```

Скрипт створить власне середовище в `%LOCALAPPDATA%\CarPot\PriceWorker`, запустить тестову чергу й Worker на
`127.0.0.1`, виконає `examples/request.json`, покаже відповідь і все зупинить. Інша деталь: `-Request file.json`.
Зразки: `examples/xc90_control_requests.json`.

## Робота із сервером

```powershell
powershell -ExecutionPolicy Bypass -File price_engine\Start-PriceWorker.ps1 -ServerUrl https://адреса-черги
```

Перший запуск запитає токен Worker і ключ підпису. Вони зберігаються зашифрованими (DPAPI): прочитає лише цей користувач
Windows на цьому комп'ютері. Далі достатньо запустити скрипт без параметрів. Зупинити: `Ctrl+C`.

| Параметр | Дія |
|---|---|
| `-Check` | показати адресу, бази й стан зовнішніх запитів |
| `-External On` / `Off` | дозволити або заборонити зовнішній пошук (типово вимкнено) |
| `-ResetSecrets` | ввести секрети заново |
| `-Database шлях1,шлях2` | інші накопичені бази (запускати зсередини PowerShell, не через `-File`) |

Автозапуск (за бажанням): Планувальник завдань, «Під час входу», програма `powershell.exe`, аргументи
`-WindowStyle Hidden -ExecutionPolicy Bypass -File "повний\шлях\Start-PriceWorker.ps1"`. Спершу один раз запустіть уручну.

Worker не відкриває портів і не потребує публічної IP-адреси. Без зв'язку він повторює спробу з паузою до хвилини.
Другий екземпляр з тим самим каталогом даних не запуститься.

## Зовнішній пошук

Вмикається власником. Він працює, лише якщо свіжих місцевих пропозицій менше ніж три або користувач попросив оновлення.

* не більше ніж 3 сторінки на деталь і 60 на добу, пауза 3 с між запитами;
* лише сторінки номера OEM та категорії цієї деталі; внутрішній пошук сайту заборонено в `robots.txt` і не використовується;
* 401, 403 або 429 зупиняє зовнішні запити на 12 годин; обходу обмежень немає;
* відсутність заборони в правилах сайту не є письмовим дозволом. Для постійної роботи бажано отримати згоду джерела.

## Налаштування Worker

`%LOCALAPPDATA%\CarPot\PriceWorker\worker.json`, після зміни перезапустити.

| Поле `policy` | Типово | Значення |
|---|---|---|
| `min_sample` | 3 | менше пропозицій: обмежена вибірка |
| `fresh_days` | 14 | ціна вважається поточною |
| `max_age_days` | 90 | старіші не використовуються |
| `result_ttl_hours` | 72 | готова відповідь повторюється без пошуку |
| `max_pages` | 3 | зовнішніх сторінок на деталь |

Сервер має власний строк повтору: 72 год для `completed`, 1 год для `no_results`.

## Сервер черги

```
pip install -r price_engine/requirements.txt
python -m uvicorn --factory price_engine.server:from_environment --host 127.0.0.1 --port 8090
```

Запускати з кореня репозиторію **в одному процесі**, за TLS-проксі. Змінні: `PRICE_QUEUE_DATABASE` (шлях SQLite на
постійному диску), `PRICE_CLIENT_TOKEN`, `PRICE_AUDIT_TOKEN`, `PRICE_WORKER_TOKEN`, `PRICE_SIGNING_KEY`: чотири різні випадкові
значення від 32 символів. Межі задаються як `PRICE_QUEUE_<ПОЛЕ>`, наприклад `PRICE_QUEUE_PER_REQUESTER_HOUR`; перелік у
класі `Limits` файла `job_queue.py`.

Worker має лише `PRICE_WORKER_TOKEN` і `PRICE_SIGNING_KEY`. З ними можна взяти завдання й повернути результат, але не
створити, прочитати чи скасувати завдання клієнта. Доступу до БД Warehouse немає ні в черги, ні в Worker.

Заміна секрету: змінити на сервері, перезапустити, на ПК виконати `-ResetSecrets`.

## Несправності

| Ознака | Дія |
|---|---|
| `worker_offline` | запустити скрипт; завдання виконається саме (чекає до години) |
| `no connection to the server: 401` | токен не збігається: `-ResetSecrets` |
| `no connection to the server: ValueError` | ключ підпису не збігається: `-ResetSecrets` |
| `external: unavailable`, `source_blocked` | джерело відмовило; почекати 12 годин |
| `older_observations` | оновити дані в Catalogue Studio або дозволити зовнішній пошук |

Журнал: `%LOCALAPPDATA%\CarPot\PriceWorker\data\logs\worker.log`. Секретів і тексту запитів у ньому немає.

## Тести

```
pip install -r price_engine/requirements-dev.txt
python -m pytest -q price_engine/tests
python -m price_engine.acceptance --database ШЛЯХ\local_aleto.sqlite3 --out НОВИЙ_КАТАЛОГ [--external]
```

Тести не використовують мережу й реальні дані. Приймання запускає справжні процеси на накопиченій базі.
Файли `audit.json` приймання містять походження цін: не публікувати.
