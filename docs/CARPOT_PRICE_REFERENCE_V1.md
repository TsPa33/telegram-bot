# Контракт `carpot.price-reference.v1`

Ринковий орієнтир ціни для **однієї** вживаної деталі. Джерело істини для полів: `price_engine/contract.py`
(зайві поля відхиляються). Warehouse ще не інтегровано; цей документ призначений для майбутньої інтеграції.

**Орієнтир не є ціною продажу.** `is_sale_price` завжди `false`. Ціна на складській картці змінюється лише після
підтвердження користувачем.

## Запит

`POST /v1/price-jobs`, заголовки:

| Заголовок | Значення |
|---|---|
| `Authorization` | `Bearer <client token>`; лише на backend, ніколи в браузері |
| `X-Requester` | непрозорий ідентифікатор складу, 1–80 символів `A-Za-z0-9_.:-`; Worker його не отримує |
| `Idempotency-Key` | новий для кожної дії користувача; повтор HTTP-запиту надсилає той самий ключ |

```json
{"request": {"canonical_type_id": "UUID типу з Master Catalogue", "name": "Стартер", "oem": ["31407197"],
  "manufacturer": "Volvo", "model": "XC90", "generation": "II (256)", "year": 2016, "modification": "T6 AWD", "engine": "T6",
  "placement": {"side": "unknown", "position": "unknown", "mount": []}, "condition": "used", "assembly": null, "currency": "UAH"},
 "refresh": false}
```

* Обов'язкові: `canonical_type_id`, `name`, `manufacturer`, `model`. `oem` може бути порожнім.
* `side`: `left|right|unknown`; `position`: `front|rear|unknown`; `mount`: `upper|lower|inner|outer`.
  `not_specified` каталогу відповідає `unknown`.
* `condition`: `used|damaged|new_original`; `assembly`: `complete|bare|null`; `currency`: `UAH|USD`.
* З каталогу передавати OEM зі статусами `source_linked` і `generation_candidate`, не більше 30.
* VIN, телефон, e-mail, імена та ID складської картки не передавати. VIN, телефон та e-mail сервер відхиляє з 422 і не
  повторює у відповіді. Імена автоматично розпізнати не можна, тому не передавати їх мусить інтеграція.
* `refresh: true` просить новий пошук попри готову відповідь. Лише за явною дією користувача.

Відповідь: 201 для нового завдання, 200 для наявного. ID завдання створює сервер.

## Завдання

`GET /v1/price-jobs/{job_id}`, `POST /v1/price-jobs/{job_id}/cancel`, `GET /v1/status`.

| `state` | Кінцевий | Значення |
|---|---|---|
| `queued` | ні | чекає на Worker |
| `worker_offline` | ні | чекає, але Worker не виходить на зв'язок; виконається, коли він повернеться |
| `running` | ні | виконується |
| `completed` | так | є прийняті пропозиції |
| `no_results` | так | придатних пропозицій немає; усі ціни `null` |
| `failed` | так | причина в `error`: `queue_expired`, `worker_offline_too_long`, `lease_expired`, `timeout`, `worker_error`, `worker_restarted`, `invalid_request` |
| `cancelled` | так | скасовано користувачем |

Опитувати раз на 2–3 с, доки `terminal` не стане `true`. Поле `reused: true` означає готову відповідь на таке саме запитання.

Помилки: 401 токен; 404 чуже або невідоме завдання; 409 `idempotency_key_reused`, `already_finished`; 413 розмір;
422 поля; 429 `too_many_requests`; 503 `queue_full`.

## Результат

`result` є лише у `completed` і `no_results`. Грошові значення: рядки з двома знаками.

| Поле | Значення |
|---|---|
| `market_reference.found` / `accepted` | розглянуто / прийнято пропозицій |
| `minimum`, `maximum`, `average`, `median` | за всіма прийнятими, разом з аномальними |
| `recommended`, `recommended_basis` | середня; якщо є аномальні ціни, середня без них (`average_without_outliers`) |
| `outliers` | аномальні ціни, `low` або `high` |
| `limited_sample` | прийнято менше ніж 3 |
| `confidence` | `none`, `low`, `medium`, `high`; з одним джерелом не вище ніж `medium` |
| `confidence_reasons` | `exact_oem`, `limited_sample`, `older_observations`, `mixed_variants`, `wide_price_range`, `type_by_name_only`, `single_source`, `no_offers` тощо |
| `searched_at`, `observed_from`, `observed_to` | дата пошуку й дати, коли ціни справді бачили |
| `tiers` | `exact_oem`, `name_model`, `compatible_link` |
| `variants` | та сама статистика окремо за OEM, комплектністю й технологією |
| `rejections` | причина, український текст, кількість |
| `search.external` | `not_needed`, `disabled`, `used`, `unavailable`, `budget_exhausted` |

Рекомендації для UI:

* показувати дату спостереження, кількість і довіру поруч із ціною;
* за `mixed_variants` показувати `variants`: середня LED і галогенної фари не є ціною жодної з них;
* `no_results` показувати як «орієнтира немає», не як нуль.

Назв джерела, посилань, заголовків і артикулів у відповіді немає. Вони доступні тільки за окремим audit-токеном:
`GET /v1/audit/price-jobs/{job_id}`.

## Сумісність

Нове необов'язкове поле можна додати у v1. Зміна значення, типу чи обов'язковості поля означає `v2`.
