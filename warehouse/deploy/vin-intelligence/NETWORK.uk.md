# Мережа: Warehouse (Railway) → VIN Intelligence (d13-srv)

Стан: на d13-srv працюють ZeroTier і sshd (порт 3340), nginx; Tailscale немає. У Railway вже є два
Tailscale-релеї в режимі userspace з вихідним HTTP-проксі (`TS_OUTBOUND_HTTP_PROXY_LISTEN`):
`carpot-oracle-relay` (catalogue-staging) і `carpot-aleto-tailnet-proxy` (warehouse-staging,
`http://carpot-aleto-tailnet-proxy.railway.internal:1056`). PostgreSQL ніколи не публікується.
Пакет **нічого в мережі не змінює**; API слухає лише `127.0.0.1:8640`.

| Варіант | Що потрібно | Плюси | Мінуси |
|---|---|---|---|
| **A. Наявний tailnet-релей (рекомендовано)** | власник встановлює Tailscale на d13-srv у той самий tailnet, ACL лише на порт 8640 від релея; у `runtime.env` `VIN_INTELLIGENCE_BIND=<tailscale IP>`; у Railway `VIN_INTELLIGENCE_URL=http://d13-srv.<tailnet>.ts.net:8640`, `VIN_INTELLIGENCE_PROXY=http://carpot-aleto-tailnet-proxy.railway.internal:1056` | без нових сервісів у Railway, перевірений шаблон Aleto/Oracle, шифрування WireGuard, токен API | новий агент мережі на Debian (потребує погодження) |
| B. ZeroTier | Railway-контейнер у мережі ZeroTier | ZeroTier уже є на Debian | у Railway немає TUN; userspace-клієнт ZeroTier — новий нестандартний компонент |
| C. Pull-модель (як Data Studio agent) | черга в Railway, агент на Debian забирає запити | без вхідних з'єднань | +секунди затримки на кожне визначення VIN, нова черга |
| D. nginx + HTTPS назовні | зміна nginx і брандмауера | без VPN | відкритий порт в інтернет, зміна чинного nginx — не погоджено |

`RemoteDecoder` у Warehouse приймає лише HTTPS або приватні адреси (`*.ts.net`, `100.x`,
`127.0.0.1`) і підтримує `VIN_INTELLIGENCE_PROXY`. Хибний токен або недоступність → статус
«недоступно» (не «не знайдено»), Warehouse пропонує «Повторити» / «Перейти в каталог».

Перевірка після вибору варіанта A (з контейнера Warehouse):
```bash
curl -x http://carpot-aleto-tailnet-proxy.railway.internal:1056 http://d13-srv.<tailnet>.ts.net:8640/health
```
