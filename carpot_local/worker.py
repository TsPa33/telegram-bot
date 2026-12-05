import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from uuid import uuid4

from bridge_types import Event, Heartbeat, ProcessObservation, now
from bridge_types.wire import sign
from . import spool
from .capture import windows_process


class AgentHTTPError(Exception):
    def __init__(self, code, reason=""):
        self.code, self.reason = code, reason


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class Transport:
    def __init__(self, config, key, *, response_limit=8192, timeout=8):
        self.response_limit, self.timeout = response_limit, timeout
        self.config, self.key = config, key
        self.opener = urllib.request.build_opener(NoRedirect())

    def post(self, route, value=None):
        path = "/v1/agent/" + route
        payload = json.dumps(value if value is not None else {}, separators=(",", ":")).encode()
        nonce, timestamp = str(uuid4()), str(int(time.time()))
        signature = sign(self.key, "POST", path, self.config.agent_id, timestamp, nonce, payload)
        request = urllib.request.Request(
            self.config.url + path, data=payload, method="POST",
            headers={"Authorization": f"Bridge-HMAC {self.config.agent_id}:{signature}",
                     "X-Bridge-Nonce": nonce, "X-Bridge-Timestamp": timestamp, "Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.loads(response.read(self.response_limit))
        except urllib.error.HTTPError as exc:
            with exc:
                try:
                    data = json.loads(exc.read(4096))
                    reason = data.get("detail", "") if isinstance(data, dict) else ""
                except (ValueError, OSError):
                    reason = ""
            raise AgentHTTPError(exc.code, reason) from None


def flush(state, transport, rows):
    """Keep unacknowledged rows. Isolate validation failures before discarding."""
    if not rows:
        return
    try:
        events = [Event.model_validate_json(row["event"]).model_dump(mode="json") for row in rows]
        reply = transport.post("events", {"events": events})
        if reply["inserted"] + reply["duplicates"] != len(rows):
            raise ValueError("invalid ingestion receipt")
    except AgentHTTPError as exc:
        if exc.code not in (413, 422):
            raise
        if len(rows) == 1:
            spool.acknowledge(state, rows, dropped=True)
            return
        half = len(rows) // 2
        flush(state, transport, rows[:half])
        flush(state, transport, rows[half:])
        return
    spool.acknowledge(state, rows)


def atomic_text(path, text):
    atomic_bytes(path, text.encode("utf-8"))


def atomic_bytes(path, content):
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            for attempt in range(5):
                try:
                    os.replace(tmp.name, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)


@contextmanager
def worker_lock(state):
    with (state / "worker.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b" ")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def daemon(config, state, transport):
    spool.initialize(state)
    spool.bind(state, config)
    pid_created_at = None
    if os.name == "nt":
        import psutil
        pid_created_at = psutil.Process().create_time()
    instance = str(uuid4())
    stop = state / f"stop-{instance}"
    status = state / "worker.json"
    connected, registered = False, False
    last_beat, last_failure, pause = None, None, 1
    heartbeat_at, retry_at = 0, 0

    def update_status(running):
        atomic_text(status, json.dumps({
            "instance": instance, "pid": os.getpid(), "pid_created_at": pid_created_at,
            "running": running, "connected": connected and running,
            "last_heartbeat_at": last_beat, "last_failure": last_failure, "updated_at": now().isoformat(),
        }))

    with worker_lock(state):
        update_status(True)
        try:
            while not stop.exists():
                clock = time.monotonic()
                if clock >= retry_at:
                    try:
                        if not registered:
                            identity = transport.post("register")
                            if (identity.get("project"), identity.get("agent_id")) != (config.project, config.agent_id):
                                last_failure = "project_or_agent_mismatch"
                                break
                            registered = True
                        if clock >= heartbeat_at:
                            heartbeat = Heartbeat(**dict(spool.counts(state)), processes=[
                                ProcessObservation(session_id=row["session"], state=windows_process(row))
                                for row in spool.witnesses(state)
                            ])
                            last_beat = transport.post("heartbeat", heartbeat.model_dump(mode="json"))["server_time"]
                            heartbeat_at = time.monotonic() + config.heartbeat_seconds
                        flush(state, transport, spool.pending(state))
                        connected, last_failure, pause = True, None, 1
                    except (OSError, AgentHTTPError, ValueError, KeyError, TypeError) as exc:
                        connected = False
                        if isinstance(exc, AgentHTTPError):
                            last_failure = f"http_{exc.code}"
                            if exc.reason == "agent_not_registered" or exc.code == 401:
                                registered = False
                        else:
                            last_failure = "transport_or_storage_error"
                        retry_at = time.monotonic() + pause
                        pause = min(pause * 2, 60)
                update_status(True)
                time.sleep(1)
        finally:
            update_status(False)
            stop.unlink(missing_ok=True)
