import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

SLUG = re.compile(r"[a-z][a-z0-9-]{0,47}")
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
READ = "bridge:read"
COORDINATE = "bridge:coordinate"
ADMIN = "bridge:admin"


def checked_url(value, *, issuer=False):
    url = urlsplit(value)
    loopback = url.hostname in {"localhost", "127.0.0.1"}
    if (url.scheme != "https" and not (loopback and url.scheme == "http")) or (
        not url.hostname or url.username or url.password or url.query or url.fragment
        or (issuer and url.path != "/") or (not issuer and url.path)
    ):
        raise ValueError("invalid bridge or issuer URL")
    return value


@dataclass(frozen=True)
class Agent:
    project: str
    secret: str
    files: frozenset[str]


@dataclass(frozen=True)
class Settings:
    db: str
    public_url: str
    issuer: str
    agents: dict[str, Agent]
    # Map verified OAuth subject identifiers to their project roles.
    members: dict[str, dict[str, str]]
    read_clients: frozenset[str]
    management_clients: frozenset[str]
    retention_days: int = 30
    offline_seconds: int = 120
    rate_limit: int = 300

    @property
    def resource(self):
        return self.public_url + "/mcp"

    @classmethod
    def from_env(cls):
        from pydantic import TypeAdapter
        from bridge_types import SafePath

        agents = {}
        for agent_id, config in json.loads(os.environ["BRIDGE_AGENTS_JSON"]).items():
            if not SLUG.fullmatch(agent_id) or not SLUG.fullmatch(config["project"]):
                raise ValueError("invalid agent/project identifier")
            if not KEY.fullmatch(config["secret"]):
                raise ValueError("agent keys require at least 32 bytes of randomness")
            names = TypeAdapter(list[SafePath]).validate_python(config.get("files", []))
            agents[agent_id] = Agent(config["project"], config["secret"], frozenset(names))
        if len({agent.secret for agent in agents.values()}) != len(agents):
            raise ValueError("agent keys must be unique")
        members = json.loads(os.environ["BRIDGE_MEMBERS_JSON"])
        for subject, projects in members.items():
            if not subject or len(subject) > 255 or subject.endswith("@clients"):
                raise ValueError("invalid human OAuth subject")
            for project, role in projects.items():
                if not SLUG.fullmatch(project) or role not in {"reader", "coordinator", "owner"}:
                    raise ValueError("invalid membership")
        read_clients = frozenset(os.environ["BRIDGE_READ_CLIENT_IDS"].split())
        management_clients = frozenset(os.getenv("BRIDGE_MANAGEMENT_CLIENT_IDS", "").split())
        if not read_clients or read_clients & management_clients:
            raise ValueError("read and management OAuth clients must be distinct")
        retention = int(os.getenv("BRIDGE_RETENTION_DAYS", "30"))
        offline = int(os.getenv("BRIDGE_OFFLINE_SECONDS", "120"))
        rate = int(os.getenv("BRIDGE_RATE_LIMIT", "300"))
        if not 1 <= retention <= 365 or not 30 <= offline <= 3600 or not 30 <= rate <= 10_000:
            raise ValueError("retention, offline threshold or rate limit out of range")
        return cls(os.environ["DATABASE_URL"], checked_url(os.environ["BRIDGE_PUBLIC_URL"]),
                   checked_url(os.environ["BRIDGE_OAUTH_ISSUER"], issuer=True), agents, members,
                   read_clients, management_clients, retention, offline, rate)
