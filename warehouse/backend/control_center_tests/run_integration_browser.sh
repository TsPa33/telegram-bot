#!/usr/bin/env bash
set -euo pipefail

: "${WAREHOUSE_DATABASE_URL:?Use a disposable loopback Warehouse database}"
: "${CARPOT_BILLING_TEST_DSN:?Use a disposable loopback Billing database}"
: "${CONTROL_CENTER_BROWSER_ADMIN_URL:?Use a disposable loopback CRM database}"
: "${CONTROL_CENTER_INTEGRATION_DIR:?Provide a private fixture output directory}"

repo=$(cd "$(dirname "$0")/../../.." && pwd)
cd "$repo"
export PYTHONPATH="$repo:$repo/warehouse/backend"
export CONTROL_CENTER_BROWSER_TEST=1
export WAREHOUSE_ENV=staging WAREHOUSE_COOKIE_SECURE=true
export WAREHOUSE_PUBLIC_ORIGIN=https://127.0.0.1:5441 WAREHOUSE_CRM_ORIGIN=https://127.0.0.1:5269
export WAREHOUSE_CATALOGUE_WORKER_ENABLED=false WAREHOUSE_AUTO_OEM_ENABLED=false
export WAREHOUSE_GLOBAL_BILLING_ENABLED=true WAREHOUSE_BILLING_ENVIRONMENT=sandbox
export WAREHOUSE_BILLING_API_URL=https://127.0.0.1:5442
export WAREHOUSE_BILLING_SERVICE_KEY='isolated-synthetic-billing-delivery-key'
export WAREHOUSE_CONTROL_OPERATIONS_KEY='isolated-synthetic-warehouse-key-12345'
export CONTROL_CENTER_WAREHOUSE_OPERATIONS_KEY="$WAREHOUSE_CONTROL_OPERATIONS_KEY"
export CONTROL_CENTER_WAREHOUSE_OPERATIONS_URL=https://127.0.0.1:5441 CONTROL_CENTER_WAREHOUSE_WEB_ORIGIN=https://127.0.0.1:5441
export CONTROL_CENTER_BILLING_KEY='isolated-synthetic-staff-billing-key'
export CONTROL_CENTER_BILLING_URL=https://127.0.0.1:5442 CONTROL_CENTER_BILLING_ADMIN_ENABLED=true
export BILLING_STAFF_ADMIN_ENABLED=true BILLING_STAFF_READ_ENABLED=true
export CONTROL_CENTER_BROWSER_ORIGIN=https://127.0.0.1:5269 CONTROL_CENTER_AUTH_MODE=password-only
export CONTROL_CENTER_BROWSER_STATIC_DIR="${CONTROL_CENTER_BROWSER_STATIC_DIR:-$repo/warehouse/frontend/dist-control}"
export WAREHOUSE_INTEGRATION_STATIC_DIR="${WAREHOUSE_INTEGRATION_STATIC_DIR:-$repo/warehouse/frontend/dist}"
fixture=$CONTROL_CENTER_INTEGRATION_DIR
mkdir -p -m 700 "$fixture"
umask 077
export SSL_CERT_FILE="$fixture/cert.pem"
export CONTROL_CENTER_BROWSER_TLS_CERT="$fixture/cert.pem" CONTROL_CENTER_BROWSER_TLS_KEY="$fixture/key.pem"
export CONTROL_CENTER_BROWSER_FIXTURE_FILE="$fixture/browser.json" CONTROL_CENTER_BROWSER_INTEGRATION_FILE="$fixture/fixture.json"
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj /CN=localhost \
  -addext 'subjectAltName=IP:127.0.0.1,DNS:localhost' -keyout "$fixture/key.pem" -out "$fixture/cert.pem" \
  > "$fixture/certificate.log" 2>&1

python_bin=${CONTROL_CENTER_INTEGRATION_PYTHON:-python}
backend=warehouse/backend/control_center_tests
"$python_bin" "$backend/integration_fixture.py" seed > "$fixture/seed.log" 2>&1
"$python_bin" "$backend/integration_fixture.py" warehouse > "$fixture/warehouse.log" 2>&1 &
warehouse_pid=$!
"$python_bin" "$backend/integration_fixture.py" billing > "$fixture/billing.log" 2>&1 &
billing_pid=$!
"$python_bin" "$backend/browser_server.py" > "$fixture/control.log" 2>&1 &
control_pid=$!
trap 'kill "$warehouse_pid" "$billing_pid" "$control_pid" 2>/dev/null || true' EXIT

for port in 5441 5442 5269; do
  for attempt in {1..40}; do
    if curl --fail --silent --cacert "$SSL_CERT_FILE" "https://127.0.0.1:$port/health" >/dev/null; then break; fi
    sleep 0.5
  done
  curl --fail --silent --cacert "$SSL_CERT_FILE" "https://127.0.0.1:$port/health" >/dev/null
done
cd warehouse/frontend
node tests/control-center-integration-browser.mjs | tee "$fixture/scenarios.json"
