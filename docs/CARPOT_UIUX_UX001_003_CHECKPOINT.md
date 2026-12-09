# CHECKPOINT — CarPot UI/UX UX-001–003 інтегровано в Data Studio

Дата: 08–09.12.2026 · Статус: **розгорнуто на staging; візуальне приймання власником ще не підтверджене**.

## 1. Гілки та SHA

| Що | Гілка / ref | SHA |
|---|---|---|
| Цільова гілка після злиття | `feature/carpot-data-studio` | `6f67af21e7d44f9e919458d783666bfe4551d3fe` (merge PR #626) |
| Гілка змін (не видалена) | `feature/carpot-uiux-themes-cards-20261208` | `33b0aba75feb8242adcc99fd4cd197093052a8c6` |
| Резерв Data Studio до злиття | `backup/carpot-data-studio-pre-uiux-20261208` | `e41944250b4cd5b3ac2baad9956848e355cfb246` |
| Резерв гілки UI/UX до CI-виправлень | `backup/carpot-uiux-themes-cards-20261208` | `991cf95a6f837e30b83c7616cceb77859a2c617e` |
| CRM VIN (без змін) | `feature/crm-vin-management` | `981abef0115f0987a51b7de4fe42ade875ecc567` |

PR: https://github.com/TsPa33/telegram-bot/pull/626 — merge commit, без force push; жодну гілку не видалено.

## 2. Що увійшло (9 комітів)

CRM VIN Management / PartsBond — на staging backend уже з 07.12 через `feature/crm-vin-management`:
- `b44a8c31` Implement owner-only CRM VIN management and durable VIN cache
- `3089bd49` Fix VIN management CI test isolation
- `12c24944` Align CRM VIN regression with local-only lookup contract
- `b8d571a9` Fix PartsBond VIN normalization and durable raw response storage
- `981abef0` CRM VIN 1.2: budget management, reconciliation and controlled retries

UI/UX:
- `fcd56b67` UX-001..003: незалежні стиль × день/ніч, компактний перемикач, картки запчастин
- `991cf95a` Зафіксовано погодження палітр (шампань `#E5D4AF`, контур Onyx Day лишається)
- `a1c27c22` Тест mobile-search-v23 приведено до затвердженого UX-002.1 (`contain`, слот 76–128 px)
- `33b0aba7` Виправлено регресію, яку знайшов CI: на mobile назва знову 18 px і більша за ціну (16 px), як у затвердженому v23

## 3. Тести

| Перевірка | Результат |
|---|---|
| GitHub CI на PR #626 (фінальний прогін) | **19/19 pass**: vin-backend (Postgres), crm-frontend, Integrated dismantling → stock → checkout ×2, Global Billing checkout (Chromium + WebKit), corporate-browser, frontend-browsers, warehouse-full, warehouse-regressions, staging-integration, finance, billing-compatibility тощо |
| Попередні прогони CI | 2 падіння `mobile-search-v23` → виправлено комітами `a1c27c22`, `33b0aba7` |
| Локально `node --test tests/*unit*.mjs` | 670/671; `catalogue-stabilization-unit` падає й на базовому коді (не пов'язано) |
| Локально `npm run build`, CRM build, `tsc --noEmit`, `compileall` | pass |
| `tests/uiux-themes-unit.mjs` / `uiux-themes-browser.mjs` | 7/7, 3/3 |
| Локальний mobile 320/390/430 | назва 18 px > ціна 16 px, фото 80–103 px, без горизонтального скролу |

Backend-тести VIN локально на Windows не запускались (lock-файл під Linux); авторитетний прогін — `vin-backend` у CI з Postgres. Тести PartsBond використовують `httpx.MockTransport` — без платних запитів.

## 4. Railway staging (`warehouse-staging`)

- Фронтенд — сервіс `confident-sparkle`. Його джерело було зафіксоване на коміті `e4194425`, тому push у гілку не деплоївся, а «redeploy from source» повернув би старий дизайн. **Виправлено:** джерело — гілка `feature/carpot-data-studio` без фіксації коміту (rootDirectory `/warehouse`, Dockerfile і watch-шляхи без змін). Тепер наступні push у Data Studio деплоять код із новим дизайном.
- **Deployment `e2e76895-7816-4c15-af93-686c99dd912f`** — SUCCESS, коміт `6f67af21`.
- `carpot-price-queue` (теж слідкує за Data Studio): SKIPPED (`bcd018b8-…`), його watch-шляхи не змінені.
- Backend `telegram-bot` і `carpot-control-preview` — без змін (`feature/crm-vin-management`, `95fccb35`, `8a241c35`).
- Production не змінювався: сервіси production слідкують за `main`.
- Інцидент 08.12 20:49–20:52 UTC: перший ручний `railway up` з Windows-пакета (CRLF у `frontend-start.sh`) → 502 приблизно на 3 хв. Виправлено LF-перезбіркою (`c95b5457`), тепер замінено деплоєм із гілки.

## 5. Перевірка працездатності staging (без входу в акаунт)

https://confident-sparkle-warehouse-staging.up.railway.app — `/health` 200, `/control/` 200, backend `/health` 200, `/api/v1/auth/options` 200.
Тема застосовується до першого рендеру: MG ніч `#e5d4af`, Forest день `#176b53`, Onyx день `#075544`, Forest ніч `#65c5a4`. На 1440/390/320 px — 0 помилок JS і 0 горизонтального скролу.
**Не перевірено на staging:** Пошук, Автомобілі, Склад і вікно авто з реальними даними (потрібен вхід власника). Їх перевіряв CI і локальні тести на синтетичних даних.

## 6. Обмеження та відкриті пункти

- Візуальне приймання власником на staging — **очікує підтвердження**.
- CRM має власну палітру (золоті елементи в MG ніч); редизайн CRM поза пакетом.
- Окремі рідкісні екрани (парсер, імпорт каталогу, Billing) у MG/Forest день мають нейтральні кольори Onyx.
- У `feature/carpot-data-studio` відкриті PR інших задач (#621, #622, #624). Їх не змінювали; після злиття їм може знадобитися rebase.
- Не змінювались: production, Billing, тарифи, API-контракти, схема БД, реальні складські дані; платних API-запитів не було.
