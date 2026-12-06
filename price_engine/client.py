"""Ask the queue for one price, as the future Warehouse integration will.

    python -m price_engine.client request.json [--refresh] [--wait 120] [--audit]

Environment: PRICE_SERVER_URL, PRICE_CLIENT_TOKEN (and PRICE_AUDIT_TOKEN for --audit).
"""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

from price_engine.worker import checked_url


class Client:
    def __init__(self, url, token, requester="manual"):
        self.http = httpx.Client(base_url=checked_url(url), timeout=20, headers={"Authorization": "Bearer " + token, "X-Requester": requester})

    def submit(self, request, *, refresh=False, key=None):
        answer = self.http.post("/v1/price-jobs", json=dict(request=request, refresh=refresh), headers={"Idempotency-Key": key or uuid.uuid4().hex})
        answer.raise_for_status()
        return answer.json()

    def read(self, job_id):
        answer = self.http.get(f"/v1/price-jobs/{job_id}")
        answer.raise_for_status()
        return answer.json()

    def wait(self, job_id, seconds):
        """Until the job ends or the time is over; the job itself goes on."""
        until = time.monotonic() + seconds
        while True:
            job = self.read(job_id)
            if job["terminal"] or time.monotonic() >= until:
                return job
            time.sleep(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--wait", type=float, default=120)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    client = Client(os.environ["PRICE_SERVER_URL"], os.environ["PRICE_CLIENT_TOKEN"])
    job = client.submit(json.loads(Path(args.request).read_text(encoding="utf-8-sig")), refresh=args.refresh)
    job = client.wait(job["job_id"], args.wait)
    if args.audit:
        answer = client.http.get("/v1/audit/price-jobs/" + job["job_id"], headers={"Authorization": "Bearer " + os.environ["PRICE_AUDIT_TOKEN"]})
        answer.raise_for_status()
        job = answer.json()
    print(json.dumps(job, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
