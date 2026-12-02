# Поточний стан CarPot

Знімок за 2 грудня 2026 року за київським часом. Гілки та CI перевірено через GitHub, розгортання через Railway, зазначені HTTP-маршрути окремими запитами. Аудит донора і статистика Aleto нижче походять із попереднього SQL-звіту власника. Приватний Warehouse PostgreSQL у цьому проході не був доступний для повторного вимірювання.

## GitHub і гілки продовження

| Напрям | Гілка і ревізія | Пакет |
| --- | --- | --- |
| Основна | `main` → `2691e92f497d207fc0b903a1612478a327133849` | За графом Git Warehouse-кандидат додає 1 193 коміти до цього ancestor. Роботу по Warehouse відновлювати з гілки нижче. [Main](https://github.com/TsPa33/telegram-bot/tree/2691e92f497d207fc0b903a1612478a327133849) |
| Warehouse staging | `fix/master-catalogue-stabilization` → `0ce28d2c4e9c7a989b75cf77a89cab7f36b48bd7` | Draft #605, база `integration/master-catalogue-046-048`. Обидва staging-сервіси працювали на цьому SHA за Railway. [#605](https://github.com/TsPa33/telegram-bot/pull/605) |
| Master exact PRD | `integration/master-catalogue-046-048` → `84cc2ddde93889473cd51afd79267c07a46b1b20` | Draft #604 → private price branch. Warehouse-кандидат додає 15 комітів без відставання. [#604](https://github.com/TsPa33/telegram-bot/pull/604) |
| Catalogue / Oracle | `feature/carpot-oracle-live-graph-20261126` → `b31d0da7c9f45c7e63888bf7514dc5354baf49cd` | Draft #584. Активний deployment `3fcc2bac77db2f82b4074ce4ce3751699d4bad91` відстає від tip на 1 коміт. Для діагностики почати з активної ревізії. [#584](https://github.com/TsPa33/telegram-bot/pull/584) |
| Studio | `integration/carpot-studio-one-click` → `38c0d6469db530e289c005e9745a9126571520b6` | Draft #601 → `integration/carpot-final-receipt-acceptance` `b3bf75c841cd0a06607e8512d1a1f2fb1f2c3dae`. Windows parser `feature/carpot-local-aleto-v11` `24cbe345` та `feature/carpot-local-aleto-v20` `87085751`. [#601](https://github.com/TsPa33/telegram-bot/pull/601) · [Windows код](https://github.com/TsPa33/telegram-bot/tree/87085751e54740b582cb4aeabd8e9ef1e3a454d9/tools/local-aleto) |
| Price / Review | `feature/carpot-private-price-coverage` `b8025788` і `review/master-catalogue-046-bridge` `92e9b05f` | Окремі draft #602 та #603. Для застосування звірити реалізацію в конкретній гілці та в кандидаті Warehouse. [#602](https://github.com/TsPa33/telegram-bot/pull/602) · [#603](https://github.com/TsPa33/telegram-bot/pull/603) |
| CRM | `feature/carpot-control-center-warehouse` → `2057de3bf5be680a2407ac887d080c9e6b472b05` | Ізольоване preview. [#539](https://github.com/TsPa33/telegram-bot/pull/539) · [Runbook](../control-center/ISOLATED_PREVIEW.md) |
| Billing sandbox | `feature/carpot-referrals-sandbox` → `4ae5a5086c0dd2633502be0e7bf7936cb640778d` | Окремо від підтримки глобального Billing у Warehouse. [#537](https://github.com/TsPa33/telegram-bot/pull/537) · [Sandbox](../billing/referrals-sandbox.md) |

Draft #598–600 зберігають походження Master, локальних типів і відображення. До merge перевірити фактичні base/head та патчі, бо між draft-гілками є спільні зміни. На паралельній роботі використовувати окремі worktrees/гілки, узгодити власника staging, зробити fetch перед commit/push і звірити пару frontend/backend після деплою. [Відкриті PR](https://github.com/TsPa33/telegram-bot/pulls?q=is%3Apr+is%3Aopen) · [Правила](CARPOT_AI_DEVELOPER_RULES.md)

## Railway, Oracle Linux і Windows

Railway project `selfless-caring`, ID `ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d`. Для образів наведено тег, для GitHub sources — branch, SHA та deployment. Порожній або невідомий health у таблиці означає, що його слід визначити за конфігурацією чи runbook перед перевіркою. [Railway project](https://railway.com/project/ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d)

### Warehouse staging і окремі sandbox/preview сервіси

Environment `warehouse-staging`, ID `e9d04365-fc5a-4ba2-84a7-275c44580fe8`. Нижченаведені deployment мали статус SUCCESS.

| Сервіс і Service ID | Source / SHA та Deployment ID | Домен, health, залежності |
| --- | --- | --- |
| `telegram-bot`, Warehouse API · `d9d632a7-5829-4093-a07b-2d9de1f4cd53` | `fix/master-catalogue-stabilization` · `0ce28d2c4e9c7a989b75cf77a89cab7f36b48bd7` · `990809c2-f121-4e16-a443-dc22835ddab0` | [Health 200](https://telegram-bot-warehouse-staging.up.railway.app/health) · Warehouse PostgreSQL, Catalogue, опційні VIN, Aleto та Billing інтеграції. |
| `confident-sparkle`, Warehouse UI · `fb258580-75b1-40eb-b0a6-3cf271438639` | Та сама гілка і SHA · `41461441-320e-402f-b9a9-e9504edf8f33` | [Health 200](https://confident-sparkle-warehouse-staging.up.railway.app/health) · [Vehicles 200](https://confident-sparkle-warehouse-staging.up.railway.app/vehicles) · Nginx до Warehouse API. |
| `postgres` · `3de41ebe-98c6-4cca-80fe-3cc8ad88994b` | `postgres:16-alpine` · `60633355-274d-41d4-9a6b-b8c3e3335719` | Приватна БД; SQL та backup під контролем середовища. |
| `Postgres-ADcL` · `1e260f3e-64c9-424b-987b-a528e35ea90f` | `ghcr.io/railwayapp-templates/postgres-ssl:18` · `ec857870-5572-4a5b-920d-2aaf71dbdb22` | Приватна БД; фактичні bindings звірити на місці без виведення значень DSN. |
| `warehouse-import-worker` · `0baa56f8-26f7-45ac-9650-6fb799ba5a80` | `feature/carpot-referral-onboarding` · `8d19160d0ceb8e1b6de4288082b23b2f4d5b118b` · `481bb395-9851-4fc2-b123-4562b83b7152` | Публічного домену немає; стежити за журналом, сумісністю DB і станом jobs. |
| `carpot-aleto-tailnet-proxy` · `8371b510-0055-470b-8b5a-39556bc0c7b4` | `tailscale/tailscale:stable` · `4f450c09-6371-4473-af09-00219f40e411` | Приватний Aleto hop, tailnet і worker/control. |
| `carpot-billing-sandbox` · `62585a49-bbd0-4adf-ad69-693967d9a1a3` | `feature/carpot-referrals-sandbox` · `4ae5a5086c0dd2633502be0e7bf7936cb640778d` · `43cd9e65-4a47-41bf-998c-9a0a3926e16b` | [Sandbox health 200](https://carpot-billing-sandbox-warehouse-staging.up.railway.app/health) · Billing PostgreSQL, LiqPay sandbox, опціональні callback. [Runbook](../billing/referrals-sandbox.md) |
| `carpot-control-preview` · `14ec32b1-c1dc-4362-be91-a3e608212832` | `feature/carpot-control-center-warehouse` · `2057de3bf5be680a2407ac887d080c9e6b472b05` · `bbb79bfb-9dd5-44b1-8c8b-336f9a72bcb0` | [Preview health 200](https://carpot-control-preview-warehouse-staging.up.railway.app/health) · CRM DB, підписані Warehouse Directory та Billing API за конфігурацією. |
| `carpot-control-preview-db` · `0911f049-2808-4d99-a395-87674ea127fd` | `feature/carpot-control-center-warehouse` · `0a04af10f4f24d2a96072f42baca27590b4a911e` · `a10a8a3d-cc12-4c3d-8557-b2ee051c1f2a` | Без публічного домену, окреме сховище preview. |

Railway для обох Warehouse сервісів позначав доступним rollback до `0fdf7c6f5e588d52aaab137566a9e6cd8df71ec4`. Попередні успішні deploy backend `1180b3cb-2eba-4c10-89f1-f6131692b222`, frontend `f3ab8c1b-2528-48b3-87ec-8d7dd4eded87`. Для інших сервісів потрібні перевірений попередній deployment, відповідний образ/код і сумісність схеми. [Процедура](CARPOT_TEST_AND_DEPLOY_GUIDE.md) · [Warehouse environment](https://railway.com/project/ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d?environmentId=e9d04365-fc5a-4ba2-84a7-275c44580fe8)

### Catalogue staging

Environment `catalogue-staging`, ID `56997e2a-48d3-4e09-88b5-01754c383cb3`. Усі чотири deployment мали статус SUCCESS.

| Сервіс і Service ID | Source / SHA і Deployment ID | Домен, health, залежності |
| --- | --- | --- |
| `catalogue-api` · `91ca00a1-d900-45d2-b7c1-f39a3c3294d8` | `feature/carpot-oracle-live-graph-20261126` · `3fcc2bac77db2f82b4074ce4ce3751699d4bad91` · `25fcd181-e67d-4442-af8e-42a379d70683` | [Health 200](https://catalogue-api-catalogue-staging.up.railway.app/health) · MySQL і read-only Oracle relay. |
| `MySQL` · `71a9a65f-436b-4182-9776-c6659211325f` | `mysql:8` · `ad2b9789-eb65-4dee-86ef-2014c1b51304` | Приватний, Catalogue schema і локальні каталожні дані. |
| `carpot-catalogue-mcp` · `22efe842-18d0-469c-8aad-928b03b01835` | `ghcr.io/railwayapp/function-bun:1.4.4` · `47438a99-9ce1-4a47-b788-e71bb1e0e2d1` | `carpot-catalogue-mcp-catalogue-staging.up.railway.app` · Catalogue API. Корінь домену відповів 404, а MCP-аудит перевірено викликом Oracle Read Only. |
| `carpot-oracle-relay` · `0a695a1f-13c8-4b87-83a4-212a88843ad9` | `tailscale/tailscale:stable` · `55e48a5a-1919-45bd-ae23-f21d889b9b92` | Приватний relay до джерельного MySQL. |

Перевірка після змін Catalogue потребує `/health` і контрольного namespace/modification через Catalogue або MCP. Деплой API спирається на [Dockerfile](../../catalogue/Dockerfile). Relay і MySQL мають власний життєвий цикл. [Catalogue environment](https://railway.com/project/ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d?environmentId=56997e2a-48d3-4e09-88b5-01754c383cb3)

### Production

Environment `production`, ID `871d5d00-41a9-46ba-8093-b9700d64a1f8`. GitHub гілка `main`.

| Сервіс і Service ID | Source / SHA і Deployment ID | Результат |
| --- | --- | --- |
| `worker` · `b088abfb-b7181-43b4-9e84-a88c46634cc8` | `main` · `2691e92f497d207fc0b903a1612478a327133849` · `364f6702-33d0-4835-8c59-c23798f8f2b9` | Останній deployment FAILED; статус раніше активного runtime не підтверджено. Railway вказує `worker-production-e30f.up.railway.app`, `carpot.com.ua` та wildcard. Запит до кореня `https://carpot.com.ua/` повернув 404. |
| `Postgres` · `4ec20f6f-b2d5-4784-8b8a-3344bb75bf0f` | `ghcr.io/railwayapp-templates/postgres-ssl:18` | Без публічного домену, deployment ID не повернено в огляді. |
| `Redis` · `a2405efb-b762-4adf-ab9f-b539b42ee4d9` | `redis:8.2.1` | Без публічного домену, deployment ID не повернено в огляді. |

Діагностика Railway класифікує FAILED як build error. За її висновком, mise 2026.5.16 почав вимагати GitHub attestation для артефакта Python 3.11.9, яка для цієї версії не опублікована. Сирий build log і стан живого runtime/бота в цьому проході не перевірено. Будь-який production deploy/rollback за прямою авторизацією власника. [Production environment](https://railway.com/project/ff2f3a14-2ffa-49ba-9b9d-9889ce98da5d?environmentId=871d5d00-41a9-46ba-8093-b9700d64a1f8)

Oracle Linux parser і control працюють за окремим systemd runbook, мають власний SQLite та локальний health. Railway ID до них не застосовуються. Поточні SHA процесів, самостійний сервер власника та стан Windows інсталяції не підтверджено. [Oracle runbook](../../warehouse/deploy/oracle/README.md) · [Інфраструктурна карта](CARPOT_ARCHITECTURE_MAP.md)

## Контрольні VIN і фактичне покриття

| VIN або контроль | Підтверджені дані | Відкрите питання |
| --- | --- | --- |
| `YV4A22PK2G1092943` | Донор №45, `df9706a2-9bb3-4d8c-8961-f47b6da80749`, Volvo XC90 II (256), 2016, T6 AWD, manufacturer 120, model 13084, Oracle K-Type `107555`. Read-only джерельний граф дав 113 типів, 33 кореневі назви, 736 різних артикулів, 459 з OEM (62,36%), 80 джерельних PRD з OEM. В ізольованому прогоні 78 допустимих посилань OEM і форми збереженої історії перевірено. | Підтвердити bulk і складські картки донора на активному SHA у staging. |
| `YV4A22PKXH1131053` | vPIC відповів 2017 Volvo XC90 Momentum AWD. | Точний Oracle ID для VIN не підтверджено. |
| `XLRTE47MS0E774889` | Довідник commercial містить DAF XF105 FT105.460, ID `8387`; аудит 3 067 артикулів, 2 482 з OEM. | Прив’язка VIN до `8387` не підтверджена. Виклик commercial graph для цього контролю повернув помилку. |
| Audi `117078` | Ізольований source replay з ручною модифікацією дав 183 заплановані позиції та 126 допустимих OEM-посилань. | Рік та VIN не підтверджувалися, кейс є перевіркою графа. |

Oracle Read Only у цьому проході повторно підтвердив обсяги артикулів і OEM для 107555 та 8387. Інші дані спираються на граф, ізольовані перевірки та [контрольна точка](../CARPOT_VIN_ORACLE_MASTER_ALETO_STABILIZATION_CHECKPOINT.md). Локальний replay Volvo створив 113 записів у тестовій БД і 0 повторно, зі збереженням перевірених ціни, запасу та історії. Цей replay стосувався джерельних позицій. Аудит 178 рядків нижче охоплював і 65 додаткових позицій.

Попередній SQL-звіт власника по staging Warehouse містить **51 777** глобальних Aleto-пропозицій, **130 821** спостереження ціни, **96 720** зв’язків із моделями, **117 169** категорійних шляхів. Для загального XC90 — **7 297** пропозицій, **7 189** з OEM, **6 667** з позитивною ціною та **6 599** з обома. У перевірених записах бракувало покоління й року. Поточна кількість і точна застосовність донора не вимірювалися повторно. [Canonical catalogue](../../warehouse/backend/app/services/canonical_catalogue.py) · [Ціновий аудит у коді](../../warehouse/backend/app/api/catalogue.py)

Попередній SQL-звіт власника по донору №45 — 178 позицій, 113 Oracle + 65 додаткових, 78 OEM (43,82%), 113 з артикулами (63,48%), 9 з рекомендованою ціною (5,06%), 39 конфліктів категорій за базовими ключами, 0 складських деталей після падіння bulk, 0 помилок при діагностичному читанні артикулів та цін. Нової транзакції або SQL-аудиту не проводили. [Дефект і повторне приймання](CARPOT_KNOWN_ISSUES.md)

## CI, деплой і приймання

- `0ce28d2c` — **протестовано**. Обидва workflows завершилися успішно, разом 9 jobs включно з warehouse-full, VIN, Catalogue, frontend, Billing, Chromium/WebKit і інтегрованим шляхом план → склад → checkout у тестових БД. [Warehouse run](https://github.com/TsPa33/telegram-bot/actions/runs/46889962080) · [Billing run](https://github.com/TsPa33/telegram-bot/actions/runs/46889962340)
- `0fdf7c6f` — **історична перевірка**, 1 347 backend PASS, 9 skips, 279 frontend PASS, 9 GitHub checks. Це контрольна цифра попередньої збірки. [Warehouse run](https://github.com/TsPa33/telegram-bot/actions/runs/46872709889) · [Billing run](https://github.com/TsPa33/telegram-bot/actions/runs/46872709836)
- `0ce28d2c` — **розгорнуто** на Warehouse backend і frontend за Railway. `/health` на обох і `/vehicles` відповіли 200. Через UI proxy `/api/v1/dismantling/readiness` без сесії відповів 401. Повний staging сценарій з авторизацією, транзакцією, фактичними цінами, залишками і журналом **не підтверджено**. [Frontend](https://confident-sparkle-warehouse-staging.up.railway.app/vehicles) · [Backend](https://telegram-bot-warehouse-staging.up.railway.app/health)
- Catalogue — **розгорнуто**, HTTP health і контрольні дані passenger доступні. Для commercial графа потрібна повторна перевірка. Billing sandbox та CRM preview **розгорнуті** ізольовано за Railway, їхні `/health` відповіли 200. Стадії production rollout і реальний комерційний платіж у цій перевірці **не підтверджені**. [Architecture](CARPOT_ARCHITECTURE_MAP.md) · [Backlog](CARPOT_RELEASE_BACKLOG.md)
