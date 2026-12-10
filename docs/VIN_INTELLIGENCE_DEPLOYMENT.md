# VIN Intelligence 1.0 — розгортання

**Стан: на Debian нічого не розгорнуто.** Прямого авторизованого доступу немає: за
`docs/CARPOT_DATA_STUDIO_CHECKPOINT.md` на d13-srv «No port is opened on Debian, and SSH is not a
working channel» (pull-модель агента). Preflight Debian не виконувався. Нижче — готовий пакет
`warehouse/deploy/vin-intelligence/` та фактично перевірене локальне середовище.

## 1. Перевірено локально (Windows, ізольовано)

| Що | Факт |
|---|---|
| PostgreSQL | власний кластер 17.12, `127.0.0.1:55442`, окремий каталог даних; кластер власника (55432) не змінювався |
| vPIC | відновлено з оригінального backup за 20 с, 1,35 ГБ |
| ASTRA | імпорт 47–59 с, 528 МБ, ідемпотентний повтор перевірено (3 повні переімпорти) |
| API | `uvicorn vin_intelligence_service.app:app` на 127.0.0.1:8640; `/health`, `/ready`, `/v1/decode`, `/metrics`; без токена — 401; некоректний VIN — 422; хибний токен на боці Warehouse → `unavailable` |
| Наскрізно | Warehouse `RemoteDecoder` → API → БД: DAF 3 кандидати → 8387; Volvo 2 → 107555 |
| Ресурси | RSS процесу 194–208 МБ; 8 потоків — 15 декодувань/с, p95 846 мс |

## 2. Ресурси для Debian (за вимірами)

* Диск: 1,36 ГБ (vPIC) + 0,53 ГБ (ASTRA) + WAL/резерв ≈ **5 ГБ** на версію; з двома версіями для
  відкату та вихідними файлами (0,75 ГБ) — **≥ 15 ГБ** вільного місця.
* RAM: служба ~0,2–0,3 ГБ на воркер; PostgreSQL `shared_buffers` 512 МБ → **2–3 ГБ** сумарно.
* CPU: 2 ядра достатньо для ~15 декодувань/с; ліміт `CPUQuota=200%` у unit-файлі.
* Попередня оцінка «4 vCPU / 8 ГБ / 50 ГБ» — із запасом; фактична потреба менша.

## 3. Порядок (лише після погодження власника)

```bash
# 0. Лише читання: стан сервера, порти 5440/8640, навантаження парсера/Price Worker
./preflight.sh > preflight-$(date +%F).txt
# 1. Пробний прогін (нічого не змінює), потім реальний
./install.sh            # DRY RUN
APPLY=1 sudo -E ./install.sh
# 2. Набори даних (версіоновані, з контрольними сумами)
APPLY=1 ./import_vpic.sh /srv/vin-intelligence/datasets/vPICList_lite_2026_11.backup 2026_11
APPLY=1 ./import_astra.sh TAS_Automobil.csv TG-Automobil.txt astra-2026-12
# 3. Токени (≥ 32 символи, два під час ротації) у /etc/vin-intelligence.env, перезапуск, /ready
```

* Окремий користувач `vinintel`, каталог `/srv/vin-intelligence`, окремий кластер `17/vinintel`
  на порту 5440 (лише localhost), ролі `vin_owner` (імпорт) і `vin_ro` (runtime:
  SELECT/EXECUTE/TEMPORARY, `statement_timeout 3s`).
* API слухає лише `127.0.0.1:8640`; назовні — тільки через Tailscale (`tailscale serve`) або
  приватний relay у Railway за зразком `carpot-oracle-relay`. PostgreSQL в інтернет не публікується.
* Warehouse: `WAREHOUSE_VIN_INTELLIGENCE=remote`, `VIN_INTELLIGENCE_URL=https://…ts.net`,
  `VIN_INTELLIGENCE_TOKEN=…` (секрет Railway, не в Git). `RemoteDecoder` відмовляється від
  нешифрованого публічного URL.

## 4. Оновлення і відкат

* vPIC: нова БД `vpic_<версія>` поруч зі старою → змінити DSN → перезапуск. Відкат — повернути DSN.
* ASTRA: новий `--dataset` (старі залишаються) → `UPDATE astra.dataset SET active = (dataset='…')`.
* Warehouse: `WAREHOUSE_VIN_INTELLIGENCE=off` миттєво повертає попередній механізм.
* Реєстр Warehouse переоцінює спостереження при зміні версій джерел.

## 5. Резервне копіювання

Набори даних відтворювані з оригіналів (контрольні суми в `datasets/*.sha256`); `backup.sh`
зберігає маніфест наборів (30 днів). Реєстр VIN — у БД Warehouse (резервні копії Warehouse).

## 6. Railway (лише читання)

* warehouse-staging, служба `telegram-bot`: розгортання `4c27b6f8-3aa5-41d9-8b47-a49d01155567` —
  **SUCCESS**, коміт `ccb01d79` (гілка `feature/crm-vin-management`), створене 2026-12-10 19:24 UTC.
* Значення змінних (`PLAN_PARTS_ENABLED=false` тощо) не читалися: змінні містять секрети, а
  незалежно від них код цієї гілки блокує платні запити. Нічого в Railway не змінювалось.
