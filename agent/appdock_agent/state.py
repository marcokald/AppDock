"""Persistent agent state, stored as JSON with atomic writes."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_REPOSITORIES = [
    "https://github.com/home-assistant/addons",
    "https://github.com/hassio-addons/repository",
]


def _default() -> dict[str, Any]:
    return {
        "api_token_hash": None,
        "ha": {"url": None, "refresh_token": None},
        "repositories": list(DEFAULT_REPOSITORIES),
        # full_slug -> installed app record
        "apps": {},
        # service name -> {"provider": full_slug, "config": {...}}
        "services": {},
        # uuid -> {"uuid", "addon", "service", "config"}
        "discovery": {},
    }


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = _default()
        if path.exists():
            loaded = json.loads(path.read_text())
            self.data.update(loaded)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-")
        with os.fdopen(fd, "w") as fh:
            json.dump(self.data, fh, indent=2)  # keep order: forms follow the app's option order
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # Convenience accessors
    @property
    def apps(self) -> dict[str, dict[str, Any]]:
        return self.data["apps"]

    @property
    def repositories(self) -> list[str]:
        return self.data["repositories"]

    @property
    def services(self) -> dict[str, dict[str, Any]]:
        return self.data["services"]

    @property
    def discovery(self) -> dict[str, dict[str, Any]]:
        return self.data["discovery"]

    def app_by_token(self, token: str) -> str | None:
        for slug, rec in self.apps.items():
            if rec.get("token") and _consteq(rec["token"], token):
                return slug
        return None


def _consteq(a: str, b: str) -> bool:
    import hmac

    return hmac.compare_digest(a.encode(), b.encode())
