import json
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from bridge_types import SafePath, Slug, StrictModel


class Config(StrictModel):
    url: str
    project: Slug
    agent_id: Slug
    roots: list[Path] = Field(min_length=1)
    allowed_files: list[SafePath] = Field(default_factory=list)
    git_executable: Path | None = None
    heartbeat_seconds: Annotated[int, Field(ge=5, le=60)] = 20
    queue_size: Annotated[int, Field(ge=100, le=100_000)] = 10_000

    @model_validator(mode="after")
    def valid_paths(self):
        url = urlsplit(self.url)
        if (url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost")
        )) or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
            raise ValueError("url must be an HTTPS origin")
        if any(not root.is_absolute() for root in self.roots):
            raise ValueError("roots must be absolute")
        self.roots = [root.resolve() for root in self.roots]
        if self.git_executable is not None and not self.git_executable.is_absolute():
            raise ValueError("git_executable must be an absolute path")
        return self

    @classmethod
    def read(cls, state):
        return cls.model_validate(json.loads((state / "config.json").read_text(encoding="utf-8-sig")))

    def root_for(self, value):
        if not isinstance(value, str) or len(value) > 2048 or not Path(value).is_absolute():
            return None
        path = Path(value).resolve()
        return next((root for root in sorted(self.roots, key=lambda p: len(p.parts), reverse=True)
                     if path == root or path.is_relative_to(root)), None)
