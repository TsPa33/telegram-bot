"""Acceptance on the real accumulated data with real processes: server, worker and client over HTTP on this computer.

    python -m price_engine.acceptance --database local_aleto.sqlite3 [--database ...] --out DIR [--external]

Writes results.json (public answers), audit.json (provenance, keep private) and report.md. Nothing is written to the
accumulated databases; their SHA-256 is compared before and after.
"""
import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from price_engine.client import Client

ROOT = Path(__file__).resolve().parents[1]
REQUESTS = Path(__file__).resolve().parent / "examples" / "xc90_control_requests.json"


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Processes:
    def __init__(self, out, databases, external):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(ROOT), PRICE_SERVER_URL=self.url, PRICE_QUEUE_DATABASE=str(out / "queue.sqlite3"),
                        PRICE_QUEUE_RETRY_SECONDS="1", PRICE_QUEUE_WORKER_OFFLINE_SECONDS="10", PRICE_QUEUE_LEASE_SECONDS="20", PRICE_QUEUE_PER_REQUESTER_HOUR="200",
                        **{name: secrets.token_urlsafe(32) for name in ("PRICE_CLIENT_TOKEN", "PRICE_AUDIT_TOKEN", "PRICE_WORKER_TOKEN", "PRICE_SIGNING_KEY")})
        self.config = out / "worker.json"
        self.config.write_text(json.dumps(dict(server_url=self.url, data_dir=str(out / "worker"), databases=[str(Path(d).resolve()) for d in databases],
                                               policy=dict(external_enabled=external), daily_pages=30, poll_seconds=2)), encoding="utf-8")
        self.log = open(out / "processes.log", "a", encoding="utf-8")
        self.server = self.worker = None

    def start_server(self):
        self.server = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "price_engine.server:from_environment", "--host", "127.0.0.1", "--port", str(self.port),
                                        "--log-level", "warning"], env=self.env, cwd=ROOT, stdout=self.log, stderr=self.log)
        for _ in range(120):
            try:
                if httpx.get(self.url + "/healthz", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.5)
        raise RuntimeError("server did not start")

    def start_worker(self):
        self.worker = subprocess.Popen([sys.executable, "-m", "price_engine.worker", "--config", str(self.config)], env=self.env, cwd=ROOT, stdout=self.log, stderr=self.log)

    @staticmethod
    def kill(process):
        if process and process.poll() is None:
            process.kill()
            process.wait()

    def close(self):
        self.kill(self.worker)
        self.kill(self.server)
        self.log.close()


def until(read, wanted, seconds=180):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        job = read()
        if job["state"] in wanted:
            return job
        time.sleep(0.3)
    raise RuntimeError(f"expected {wanted}, last state {job['state']}")


def run(out, databases, external):
    out.mkdir(parents=True, exist_ok=False)
    requests = json.loads(REQUESTS.read_text(encoding="utf-8"))
    before = {d: digest(d) for d in databases}
    p, checks, results, audit = Processes(out, databases, external), [], {}, {}

    def check(name, ok, detail):
        checks.append(dict(check=name, ok=bool(ok), detail=detail))
        print("OK  " if ok else "FAIL", name, "-", detail)
    try:
        p.start_server()
        client = Client(p.url, p.env["PRICE_CLIENT_TOKEN"], "acceptance")
        ended = ("completed", "no_results", "failed", "cancelled")

        first = client.submit(requests["generator"], key="generator")
        check("worker is off", first["state"] == "worker_offline" and not first["terminal"], first["state"])
        p.start_worker()
        until(lambda: client.read(first["job_id"]), ("running",))
        p.kill(p.worker)
        p.start_worker()
        until(lambda: client.read(first["job_id"]), ("queued", "worker_offline"), 30)
        until(lambda: client.read(first["job_id"]), ("running",))
        p.kill(p.server)
        time.sleep(4)
        p.start_server()
        job = until(lambda: client.read(first["job_id"]), ended)
        check("worker killed and server restarted during one job", job["state"] == "completed" and job["attempts"] <= 3, f"{job['state']}, attempts {job['attempts']}")

        for name, request in requests.items():
            started = time.monotonic()
            job = client.submit(request, key=name)
            job = client.wait(job["job_id"], 180)
            results[name] = dict(job, part=request["name"], seconds=round(time.monotonic() - started, 1))
            answer = client.http.get("/v1/audit/price-jobs/" + job["job_id"], headers={"Authorization": "Bearer " + p.env["PRICE_AUDIT_TOKEN"]})
            audit[name] = answer.json()
            m = job["result"]["market_reference"] if job["result"] else {}
            check(f"{request['name']}", job["state"] == ("no_results" if name == "no_offers" else "completed"),
                  f"{job['state']}: found {m.get('found')}, accepted {m.get('accepted')}, recommended {m.get('recommended')} {m.get('currency')}")

        same_key = client.submit(requests["starter"], key="starter")
        check("the same click sent twice", same_key["job_id"] == results["starter"]["job_id"], "same job")
        repeated = client.submit(requests["starter"], key="starter-again")
        check("the same question later", repeated["state"] == "completed" and repeated["reused"], "answered by the server without a search")
        fresh = client.wait(client.submit(dict(requests["starter"], year=2017), key="starter-2017")["job_id"], 60)
        check("a new question after the outage uses the same worker", fresh["state"] == "completed" and p.worker.poll() is None, fresh["state"])
        pages = {n: r["result"]["search"] for n, r in results.items() if r["result"]}
        total = sum(s["external_pages"] for s in pages.values())
        check("external requests stay within the limit", total <= (30 if external else 0) and all(s["external_pages"] <= 3 for s in pages.values()), f"{total} pages")
        text = json.dumps(results, ensure_ascii=False).casefold()
        check("no source names in public answers", "aleto" not in text and "http" not in text, "checked")
        log = (out / "processes.log").read_text(encoding="utf-8", errors="replace") + (out / "worker" / "logs" / "worker.log").read_text(encoding="utf-8")
        check("no secrets in logs", not any(p.env[n] in log for n in ("PRICE_CLIENT_TOKEN", "PRICE_AUDIT_TOKEN", "PRICE_WORKER_TOKEN", "PRICE_SIGNING_KEY")), "checked")
    finally:
        p.close()
    check("accumulated databases are unchanged", before == {d: digest(d) for d in databases}, f"{len(databases)} files")
    for name, value in (("results.json", dict(checks=checks, results=results)), ("audit.json", audit)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    lines = ["| Деталь | Знайдено | Прийнято | Мін. | Макс. | Середня | Медіана | Орієнтир | Довіра | Зовнішні сторінки |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results.values():
        m, s = r["result"]["market_reference"], r["result"]["search"]
        lines.append("| " + " | ".join(str(v if v is not None else "—") for v in (
            r["part"], m["found"], m["accepted"], m["minimum"], m["maximum"], m["average"], m["median"], m["recommended"], m["confidence"], s["external_pages"])) + " |")
    lines += ["", *(f"* {'OK' if c['ok'] else 'ПОМИЛКА'}: {c['check']} ({c['detail']})" for c in checks)]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return all(c["ok"] for c in checks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", action="append", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--external", action="store_true")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    return 0 if run(args.out.resolve(), args.database, args.external) else 1


if __name__ == "__main__":
    raise SystemExit(main())
