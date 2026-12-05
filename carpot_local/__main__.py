import argparse
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID

from bridge_types import now
from . import spool
from .capture import MAX_HOOK_INPUT, normalize, windows_parent
from .config import Config
from .settings import configure
from .worker import Transport, daemon


def local_status(state):
    try:
        status = json.loads((state / "worker.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"running": False, "connected": False}
    if os.name == "nt":
        import psutil
        try:
            if psutil.Process(status["pid"]).create_time() != status.get("pid_created_at"):
                status["running"] = False
        except psutil.Error:
            status["running"] = False
    if (now() - datetime.fromisoformat(status["updated_at"])).total_seconds() > 45:
        status["running"] = False
    if not status["running"]:
        status["connected"] = False
    return status


def stop_worker(state):
    status = local_status(state)
    if not status.get("running"):
        return
    instance = UUID(status["instance"])
    (state / f"stop-{instance}").touch()
    for _ in range(160):
        time.sleep(0.25)
        status = local_status(state)
        if not status.get("running") or status.get("instance") != str(instance):
            return
    raise ValueError("Worker has not stopped; wait for the in-flight HTTPS request")


def main():
    parser = argparse.ArgumentParser(description="CarPot Agent Bridge Windows collector")
    parser.add_argument("--state", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "hook", "status", "stop", "init", "hooks-remove", "check-config"):
        commands.add_parser(name)
    install = commands.add_parser("hooks-install")
    install.add_argument("root", type=Path)
    args = parser.parse_args()
    state = args.state.resolve()
    try:
        if args.command == "hook":
            observed = now()
            raw = sys.stdin.buffer.read(MAX_HOOK_INPUT + 1)
            if len(raw) <= MAX_HOOK_INPUT:
                config = Config.read(state)
                event = normalize(config, json.loads(raw), observed)
                if event is not None:
                    spool.enqueue(state, event, config, windows_parent())
        elif args.command == "init":
            config = Config.read(state)
            spool.initialize(state)
            spool.bind(state, config)
        elif args.command == "status":
            status = local_status(state)
            if (state / "queue.sqlite3").is_file():
                status.update(dict(spool.counts(state)))
            print(json.dumps(status, indent=2))
        elif args.command == "stop":
            stop_worker(state)
        elif args.command in ("hooks-install", "hooks-remove"):
            config = Config.read(state) if args.command == "hooks-install" else None
            for backup in configure(state, config, getattr(args, "root", None)):
                print(f"Claude settings backup saved to {backup}")
        else:
            config = Config.read(state)
            if args.command == "run":
                key = os.environ.pop("CARPOT_BRIDGE_KEY", "")
                if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key):
                    raise ValueError("Missing or invalid bridge signing key")
                daemon(config, state, Transport(config, key))
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        # Never include the hook input, config, credentials or tracebacks in logs.
        if args.command == "hook":
            return 0
        print("CarPot Bridge operation failed. Check the config, state directory and worker status.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
