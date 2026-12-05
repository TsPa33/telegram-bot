import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from threading import Thread
from uuid import uuid4

import httpx
import jwt
import pytest
import uvicorn
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from bridge_server.auth import OAuth
from bridge_server.config import Agent, Settings
from bridge_server.main import create_app
from carpot_local import spool
from carpot_local.__main__ import local_status, stop_worker
from conftest import ISSUER, KEY


def eventually(test, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.1)
    pytest.fail("Timed out waiting for the bridge")


def test_hook_to_mcp_after_listener_reconnects(bridge, tmp_path):
    state = tmp_path / "state"
    spool.initialize(state)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        (state / "config.json").write_text(json.dumps({
            "url": origin, "project": "carpot", "agent_id": "carpot-win",
            "roots": [str(tmp_path)], "heartbeat_seconds": 5,
        }), encoding="utf-8")
        args = [sys.executable, "-m", "carpot_local", "--state", str(state)]
        session = str(uuid4())
        for name in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"):
            hook = {"session_id": session, "hook_event_name": name, "source": "startup", "cwd": str(tmp_path)}
            subprocess.run([*args, "hook"], check=True, input=json.dumps(hook), text=True, timeout=5)
        assert spool.counts(state)["pending_events"] == 4
        worker = subprocess.Popen([*args, "run"], env={**os.environ, "CARPOT_BRIDGE_KEY": KEY})
        settings = Settings(bridge.dsn, origin, ISSUER, {"carpot-win": Agent("carpot", KEY, frozenset())},
                            {"reader": {"carpot": "reader"}}, frozenset({"chatgpt"}), frozenset())
        oauth = OAuth(settings)
        key = jwt.PyJWK.from_json(jwt.algorithms.RSAAlgorithm.to_jwk(bridge.private_key.public_key()),
                                  algorithm="RS256")
        oauth.keys.get_signing_key_from_jwt = lambda token: key
        server = uvicorn.Server(uvicorn.Config(create_app(settings, oauth), log_level="error", lifespan="on"))
        server_thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        try:
            eventually(lambda: local_status(state).get("last_failure") == "transport_or_storage_error")
            assert spool.counts(state)["pending_events"] == 4
            server_thread.start()
            eventually(lambda: server.started)
            eventually(lambda: not spool.pending(state))

            async def read_report():
                headers = {"Authorization": "Bearer " + bridge.token(aud=origin + "/mcp")}
                async with httpx.AsyncClient(headers=headers, timeout=5) as client:
                    async with streamable_http_client(origin + "/mcp", http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as mcp:
                            await mcp.initialize()
                            result = await mcp.call_tool("get_latest_report", {"project": "carpot"})
                            assert not result.isError
                            assert result.structuredContent["item"]["kind"] == "turn_stop"
                            states = await mcp.call_tool("list_sessions", {"project": "carpot"})
                            assert states.structuredContent["items"][0]["observed_session_state"] == "ended"

            asyncio.run(read_report())
            assert local_status(state)["connected"]
        finally:
            try:
                stop_worker(state)
                worker.wait(timeout=6)
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    worker.wait(timeout=5)
                server.should_exit = True
                if server_thread.is_alive():
                    server_thread.join(timeout=8)
