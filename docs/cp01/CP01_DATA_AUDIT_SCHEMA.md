# CP-01 — Схема даних і журналу аудиту

Міграція: `alembic/versions/d20261209001_part_recognition_engine.py` (`down_revision = d20261206001`). Перевірено на PostgreSQL 16: upgrade → downgrade → upgrade. Усі таблиці глобальні (без `account_id`), без зовнішніх ключів на склад, ціни робочих просторів чи Billing.

| Таблиця | Призначення | Ключові обмеження |
|---|---|---|
| `recognition_jobs` | завдання обробки | `idempotency_key` UNIQUE; CHECK state/mode/actor_type |
| `recognition_results` | рішення рушія (повний JSON з доказами) + плоскі статуси для фільтрів | UNIQUE (source, catalogue, source_id, version_key); CHECK type_status |
| `recognition_proposals` | пропозиції Master (new_type, synonym, attribute, oem_link, merge_duplicates, rule, rollback_conflict) | UNIQUE (kind, key); CHECK kind/state |
| `recognition_change_batches` | пакети змін із diff (add/change/reject/conflicts/dependencies) | CHECK state |
| `recognition_catalogue_overlay` | застосовані контрольовані зміни каталогу; відкат = `active=false`, рядки не видаляються | індекс (kind, key, active) |
| `recognition_rule_versions` | версії правил/словників: автор, обґрунтування, тести, enabled | UNIQUE (kind, name, version) |
| `recognition_decisions` | Feedback: лише human/catalogue підтвердження | CHECK verdict/basis |
| `recognition_metrics` | знімки показників: визначення, чисельник, знаменник, вибірка, версія | |
| `recognition_audit_events` | журнал аудиту | `event_id` UNIQUE; CHECK category/actor_type; **тригери BEFORE UPDATE OR DELETE і BEFORE TRUNCATE → виняток** |

## Поля події аудиту

`event_id`, `occurred_at` (UTC), `category` (technical / decision / data_change / admin_action / system_operation), `actor_id`, `actor_type` (USER / SYSTEM / SERVICE), `actor_role`, `operation`, `entity_type`, `entity_id`, `old_value`, `new_value`, `reason`, `evidence_source`, `job_id`, `batch_id`, `correlation_id`, `algorithm_version`, `status`, `result`, `error`.

Операції, що журналюються: `job.create/pause/resume/cancel/retry/complete/fail/recover`, `proposals.generate`, `proposal.approve/reject`, `batch.prepare/approve/reject/apply/rollback`, `rule.register/enable/disable`, `decision.confirmed/rejected`, `export.results`. Повторна класифікація фіксується як новий `job.*` з власним `version_key`.

Розмежування:
1. Технічні логи — Python logger (ротація хоста), не в БД.
2. Історія рішень алгоритму — `recognition_results` (кожна версія окремо) + `job.complete` з підсумками.
3. Історія змін даних — `batch.apply/rollback` (data_change) + рядки overlay.
4. Дії адміністраторів — admin_action.
5. Автоматичні операції — system_operation (actor SYSTEM, `recognition-worker`).

## Секрети
`audit.redact()` замінює значення ключів password/secret/token/api_key/private_key/authorization/cookie/session і рядки з приватними ключами/JWT на `[redacted]` (модульний тест).

## Зберігання
- Аудит: без обмеження строку; застосунок не має операцій зміни/видалення, БД їх відхиляє. Архівування — лише копіюванням (pg_dump) у сховище резервних копій.
- Технічні логи: ротація хоста (Debian 12 тижнів, Railway — за політикою платформи).
- Результати: зберігаються за версією; застарілі версії можна архівувати окремим затвердженим завданням обслуговування; аудит не чіпається.

## Перевірка (PostgreSQL 16.6, локально)
```
INSERT … → INSERT 0 1
UPDATE recognition_audit_events … → ERROR: Recognition audit history is append-only
DELETE FROM recognition_audit_events → ERROR: …append-only
TRUNCATE recognition_audit_events → ERROR: …append-only
```
