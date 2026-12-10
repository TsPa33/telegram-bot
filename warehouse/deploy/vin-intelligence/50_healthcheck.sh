#!/usr/bin/env bash
# 50. Перевірка працездатності (лише читання). Код 0 — усе гаразд.
#   sudo ./50_healthcheck.sh
source "$(dirname "$0")/lib.sh"
require_root
[ "$(systemctl show -p ActiveState --value vin-intelligence)" = active ] || die "служба vin-intelligence не активна"
bind=$(awk -F= '$1=="VIN_INTELLIGENCE_BIND" {print $2}' "$RUNTIME")
base="http://${bind:-127.0.0.1}:$API_PORT"
token=$(awk -F= '$1=="VIN_INTELLIGENCE_TOKENS" {sub(/^[^=]*=/,""); split($0,a,","); print a[1]}' "$ETC/api_tokens.env")
[ -n "$token" ] || die "немає токена"

for i in $(seq 1 30); do curl -fsS -m 2 "$base/health" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 5 "$base/health" | grep -q '"status":"ok"' || die "/health"
ready=$(curl -sS -m 20 -o /tmp/vin-ready.json -w '%{http_code}' "$base/ready")
[ "$ready" = 200 ] || die "/ready повернув $ready: $(cat /tmp/vin-ready.json)"
python3 - /tmp/vin-ready.json <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["status"] == "ready", r
assert all(not p["allowed"] for p in r["paid_providers"].values()), "платний провайдер дозволено!"
print("ready: " + ", ".join(f'{k}={v["status"]} {v["ms"]}мс' for k, v in r["providers"].items()))
PY
code=$(curl -sS -m 5 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' --data '{"vin":"XLRTE47MS0E774889"}' "$base/v1/decode")
[ "$code" = 401 ] || die "запит без токена повернув $code замість 401"
for vin in XLRTE47MS0E774889 YV4A22PK2G1092943; do
  curl -fsS -m 15 -X POST -H 'Content-Type: application/json' -H "Authorization: Bearer $token" \
       --data "{\"vin\":\"$vin\"}" "$base/v1/decode" -o "/tmp/vin-$vin.json" || die "/v1/decode $vin"
done
python3 - /tmp/vin-XLRTE47MS0E774889.json /tmp/vin-YV4A22PK2G1092943.json <<'PY'
import json, sys
daf, volvo = (json.load(open(p)) for p in sys.argv[1:])
make = lambda r: {o["value"] for o in r["observations"] if o["field"] == "manufacturer"}
assert "DAF" in make(daf) and len(daf["configurations"]) >= 10, "контроль DAF не пройдено"
axles = {o["value"] for o in daf["observations"] if o["field"] == "axle_configuration"}
assert axles == {"4x2"}, axles
assert "VOLVO" in make(volvo), "контроль Volvo не пройдено"
codes = {o["value"] for o in volvo["observations"] if o["field"] == "engine_code"}
assert "B4204T27" in codes, codes
print(f'DAF: {len(daf["configurations"])} конфігурацій ASTRA, 4x2, {daf["elapsed_ms"]} мс; '
      f'Volvo: B4204T27, {volvo["elapsed_ms"]} мс')
PY
rm -f /tmp/vin-ready.json /tmp/vin-*.json
log "HEALTHCHECK OK ($base)"
