# Відкат VIN Intelligence

| Ситуація | Дія |
|---|---|
| Активація нової версії не пройшла перевірку | `40_activate.sh` сам викликає `60_rollback.sh` |
| Повернути попередні набори даних | `sudo bash scripts/60_rollback.sh` |
| Тимчасово вимкнути службу (дані залишаються) | `sudo bash scripts/60_rollback.sh --disable` |
| Відключити Warehouse від сервісу | у Railway `WAREHOUSE_VIN_INTELLIGENCE=off` (працює старий механізм) |
| Повністю видалити | `sudo CONFIRM=VIN-INTELLIGENCE APPLY=1 bash scripts/90_uninstall.sh` |

Відкат наборів: `runtime.env.prev` повертає попередню БД `vpic_<версія>`, `astra.prev` —
попередній активний набір ASTRA; служба перезапускається і проходить `50_healthcheck.sh`.

Повне видалення зупиняє й видаляє `vin-intelligence.service`, кластер `17/vinintel`
(`/srv/vin-intelligence/pgdata`), `/srv/vin-intelligence`, `/etc/vin-intelligence` і користувача
`vinintel`. Пакети PostgreSQL і чужі служби (MySQL, nginx, ZeroTier, агенти CarPot) не чіпаються.
Перед видаленням збережіть `/etc/vin-intelligence/*`, якщо токени вже передано в Railway.
