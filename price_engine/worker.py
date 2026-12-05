"""Local Price Worker: a separate process that asks the server for work over outbound HTTPS and opens no port.

    python -m price_engine.worker --config worker.json            run until stopped
    python -m price_engine.worker --config worker.json --check    show settings and local data, take no jobs
    python -m price_engine.worker --config worker.json --ask request.json    answer one request without a server

Secrets come only from PRICE_WORKER_TOKEN and PRICE_SIGNING_KEY; they are never logged or written.
"""
import argparse
import json
import logging
import os
import random
import secrets
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from price_engine import VERSION, contract
from price_engine.engine import Policy, PriceEngine
from price_engine.parser_adapter import LiveParser
from price_engine.pricing import utcnow
from price_engine.sources import Store, StudioData

LOG = logging.getLogger("price_worker")


def checked_url(url):
    parts = urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local) or not parts.hostname or parts.username or parts.query:
        raise ValueError("server_url must be https:// (http:// only for this computer)")
    return url.rstrip("/")


def load_config(path):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    unknown = set(data) - {"server_url", "worker_id", "data_dir", "databases", "policy", "daily_pages", "poll_seconds"}
    if unknown:
        raise ValueError("unknown settings: " + ", ".join(sorted(unknown)))
    expand = lambda v: (path.parent / os.path.expandvars(v)).resolve()
    return dict(server_url=checked_url(data["server_url"]), worker_id=data.get("worker_id", "windows-1"), data_dir=expand(data.get("data_dir", "data")),
                databases=[expand(p) for p in data.get("databases", [])], policy=Policy(**data.get("policy", {})),
                daily_pages=int(data.get("daily_pages", 60)), poll_seconds=max(2.0, float(data.get("poll_seconds", 5))))


def build_engine(config):
    store = Store(config["data_dir"] / "price_cache.sqlite3")
    store.prune(utcnow())
    parser = LiveParser(store, config["data_dir"], daily_pages=config["daily_pages"]) if config["policy"].external_enabled else None
    return PriceEngine(StudioData(config["databases"]), store, parser, config["policy"])


class SingleInstance:
    """Two workers on one computer would double the request rate to the source."""

    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise SystemExit("Price Worker вже запущено на цьому комп'ютері.") from None


class Worker:
    def __init__(self, engine, server_url, token, signing_key, *, worker_id="windows-1", poll_seconds=5.0, transport=None, max_pause=60.0):
        if len(token) < 32 or len(signing_key) < 32:
            raise ValueError("PRICE_WORKER_TOKEN and PRICE_SIGNING_KEY are required")
        self.engine, self.key, self.worker_id, self.poll, self.max_pause = engine, signing_key, worker_id, poll_seconds, max_pause
        self.instance, self.stopping = secrets.token_hex(16), threading.Event()
        self.http = httpx.Client(base_url=server_url, transport=transport, timeout=httpx.Timeout(20, connect=10), follow_redirects=False,
                                 headers={"Authorization": "Bearer " + token, "User-Agent": "CarPotPriceWorker/" + VERSION})
        self.connected = None

    def _info(self):
        return dict(version=VERSION, external=self.engine.policy.external_enabled, databases=len(self.engine.data.available()))

    def run(self):
        """Forever: take a job, or wait. A lost connection only makes the pause longer."""
        failures = 0
        while not self.stopping.is_set():
            try:
                worked = self.step()
                if self.connected is not True:
                    LOG.info("connected to the server")
                self.connected, failures = True, 0
                pause = 0 if worked else self.poll
            except (httpx.HTTPError, ValueError) as exc:
                failures += 1
                if self.connected is not False:
                    LOG.warning("no connection to the server: %s", type(exc).__name__ if not isinstance(exc, httpx.HTTPStatusError) else exc.response.status_code)
                self.connected = False
                pause = min(self.max_pause, self.poll * 2 ** min(failures, 6)) * random.uniform(0.8, 1.2)
            self.stopping.wait(pause)

    def step(self):
        """One poll. True when a job was handled."""
        answer = self.http.post("/v1/worker/claim", json=dict(worker_id=self.worker_id, instance=self.instance, info=self._info()))
        if answer.status_code == 204:
            return False
        answer.raise_for_status()
        envelope = answer.json()
        job = envelope.get("job")
        if not isinstance(job, dict) or not contract.verified(self.key, "job", job, envelope.get("signature", "")):
            raise ValueError("job signature is not valid")
        self._handle(job)
        return True

    def _handle(self, job):
        job_id, lease, started = job["job_id"], job["lease"], time.monotonic()
        cancel, finished = threading.Event(), threading.Event()

        def keep_lease():
            while not finished.wait(job["lease_seconds"] / 3):
                try:
                    if self.stopping.is_set() or self._post(job_id, "renew", dict(lease=lease)).status_code == 409:
                        cancel.set()  # cancelled by the user, timed out or given to another attempt
                        return
                except httpx.HTTPError:
                    pass  # the lease decides; the search continues while it may still be alive
                if time.monotonic() - started > job["job_seconds"]:
                    cancel.set()
                    return

        LOG.info("job %s started, attempt %s", job_id, job["attempt"])
        keeper = threading.Thread(target=keep_lease, daemon=True)
        keeper.start()
        try:
            request = contract.PriceRequest.model_validate(job["request"])
            result = self.engine.run(request, refresh=job["refresh"], stop=cancel)
        except InterruptedError:
            LOG.info("job %s interrupted", job_id)
            return
        except ValidationError:
            LOG.error("job %s has an invalid request", job_id)
            self._deliver(job, "fail", dict(lease=lease, code="invalid_request"), started)
            return
        except Exception as exc:  # any defect ends one attempt, never the worker
            LOG.error("job %s failed: %s", job_id, type(exc).__name__)
            LOG.debug("details", exc_info=True)
            self._deliver(job, "fail", dict(lease=lease, code="worker_error"), started)
            return
        finally:
            finished.set()
            keeper.join(timeout=1)
        signature = contract.sign(self.key, "result", dict(job_id=job_id, lease=lease, result=result))
        self._deliver(job, "complete", dict(lease=lease, result=result, signature=signature), started)
        reference = result["market_reference"]
        LOG.info("job %s %s: found %s, accepted %s, external %s, cached %s, %.1f s", job_id, result["status"], reference["found"], reference["accepted"],
                 result["search"]["external"], result["search"]["cached"], time.monotonic() - started)

    def _post(self, job_id, action, body):
        return self.http.post(f"/v1/worker/jobs/{job_id}/{action}", json=body)

    def _deliver(self, job, action, body, started):
        """Repeat through a short outage. After that the server requeues the job and the local cache answers at once."""
        pause = 1.0
        while True:
            try:
                answer = self._post(job["job_id"], action, body)
                if answer.status_code < 500 and answer.status_code != 429:
                    if answer.status_code != 204:
                        LOG.warning("job %s: server refused %s with %s", job["job_id"], action, answer.status_code)
                    return
            except httpx.HTTPError:
                pass
            if time.monotonic() - started + pause > job["job_seconds"] or self.stopping.wait(pause):
                LOG.warning("job %s: %s was not delivered", job["job_id"], action)
                return
            pause = min(pause * 2, 15)


def check(config):
    data = StudioData(config["databases"])
    print("Сервер:", config["server_url"])
    print("Каталог даних:", config["data_dir"])
    for path in config["databases"]:
        print("База:", path, "доступна" if path.is_file() else "НЕ ЗНАЙДЕНА")
    print("Зовнішні запити:", "увімкнено, до %s сторінок на добу" % config["daily_pages"] if config["policy"].external_enabled else "вимкнено")
    return 0 if data.available() or config["policy"].external_enabled else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="CarPot Price Worker")
    parser.add_argument("--config", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--ask", metavar="REQUEST.json")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    config = load_config(args.config)
    if args.check:
        return check(config)
    lock = SingleInstance(config["data_dir"] / "worker.lock")
    if args.ask:
        request = contract.PriceRequest.model_validate_json(Path(args.ask).read_text(encoding="utf-8-sig"))
        print(json.dumps(build_engine(config).run(request), ensure_ascii=False, indent=1))
        return 0
    (config["data_dir"] / "logs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        logging.StreamHandler(), RotatingFileHandler(config["data_dir"] / "logs" / "worker.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    worker = Worker(build_engine(config), config["server_url"], os.environ.get("PRICE_WORKER_TOKEN", ""), os.environ.get("PRICE_SIGNING_KEY", ""),
                    worker_id=config["worker_id"], poll_seconds=config["poll_seconds"])
    LOG.info("Price Worker %s started, external requests %s", VERSION, "on" if config["policy"].external_enabled else "off")
    try:
        worker.run()
    except KeyboardInterrupt:
        worker.stopping.set()
        LOG.info("stopped")
    del lock
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
