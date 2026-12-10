# Issue #634: the paid-provider guard denies every paid transport by default. These suites exercise
# paid flows only against mocked transports (no credentials, no network); allow the guard inside
# this test process. The zero-paid-call proof lives in vin_intelligence_tests/test_paid_guard.py.
import os as _os
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_ALLOWED", "partsbond,plan_parts,vincario,carapi,vinstate,tecalliance")
_os.environ.setdefault("CARPOT_PAID_PROVIDERS_OWNER_APPROVED", "true")
