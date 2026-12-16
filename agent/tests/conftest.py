from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from appdock_agent.manager import Manager  # noqa: E402
from appdock_agent.settings import Settings  # noqa: E402
from appdock_agent.state import State  # noqa: E402
from appdock_agent.store import Store, parse_repository  # noqa: E402

MOSQUITTO = {
    "name": "Mosquitto broker",
    "version": "6.5.0",
    "slug": "mosquitto",
    "description": "An Open Source MQTT broker",
    "arch": ["amd64", "aarch64"],
    "image": "homeassistant/{arch}-addon-mosquitto",
    "ports": {"1883/tcp": 1883, "1884/tcp": 1884},
    "map": ["ssl", "share:rw"],
    "services": ["mqtt:provide"],
    "discovery": ["mqtt"],
    "auth_api": True,
    "options": {"logins": [], "require_certificate": False, "certfile": "fullchain.pem"},
    "schema": {
        "logins": [{"username": "str", "password": "password"}],
        "require_certificate": "bool",
        "certfile": "str",
        "debug": "bool?",
    },
}

ZIGBEE = {
    "name": "Zigbee2MQTT",
    "version": "2.6.0",
    "slug": "zigbee2mqtt",
    "arch": ["amd64"],
    "image": "ghcr.io/zigbee2mqtt/zigbee2mqtt-{arch}",
    "uart": True,
    "privileged": ["NET_ADMIN"],
    "map": ["homeassistant_config:rw"],
    "services": ["mqtt:need"],
    "ingress": True,
    "panel_icon": "mdi:zigbee",
    "options": {},
    "schema": False,
}


class FakeBackend:
    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.running: set[str] = set()
        self.pulled: list[str] = []
        self.own_ip = "172.31.250.2"
        self.uptimes: dict[str, float] = {}
        self.root = Path("/")

    def host_path(self, p):
        return "/host" + str(p)

    async def image_exists(self, image):
        return image in self.pulled

    async def pull(self, image, on_progress=None):
        # Two layers, as in Docker's pull event stream.
        for event in [
            {"status": "Pulling from x", "id": "latest"},
            {"status": "Pulling fs layer", "id": "a"},
            {"status": "Pulling fs layer", "id": "b"},
            {"status": "Downloading", "id": "a", "progressDetail": {"current": 50, "total": 100}},
            {"status": "Downloading", "id": "b", "progressDetail": {"current": 100, "total": 300}},
            {"status": "Download complete", "id": "a"},
            {"status": "Download complete", "id": "b"},
            {"status": "Extracting", "id": "a", "progressDetail": {"current": 1, "total": 2}},
            {"status": "Pull complete", "id": "a"},
            {"status": "Pull complete", "id": "b"},
        ]:
            if on_progress:
                on_progress(event)
        self.pulled.append(image)

    async def recreate(self, name, spec):
        self.containers[name] = spec

    async def start(self, name):
        self.running.add(name)

    async def stop(self, name, timeout=10):
        self.running.discard(name)

    async def remove(self, name):
        self.containers.pop(name, None)
        self.running.discard(name)

    async def state(self, name):
        if name not in self.containers:
            return "missing"
        return "started" if name in self.running else "stopped"

    async def status(self, name):
        state = await self.state(name)
        return {"state": state, "uptime": self.uptimes.get(name, 999) if state == "started" else None,
                "health": None}

    async def network_gateway(self, network):
        return "172.30.32.1"

    async def published_ports(self, name):
        spec = self.containers.get(name) or {}
        out = {}
        for key, binds in (spec.get("HostConfig", {}).get("PortBindings") or {}).items():
            out[key] = int(binds[0]["HostPort"] or 49153)  # "" = Docker picks a port
        return out

    async def ip_address(self, name, network):
        return "172.30.32.10" if name in self.containers else None

    async def logs(self, name, tail=200):
        return f"logs of {name}\n"


class FakeHA:
    def __init__(self) -> None:
        self.url = None
        self.refresh_token = None
        self.logins = {("alice", "secret")}

    def configure(self, url, token):
        self.url, self.refresh_token = url, token

    @property
    def configured(self):
        return bool(self.url)

    async def core_version(self):
        return "2026.12.2"

    async def probe(self, url, token):
        return "unreachable" not in url

    async def validate_login(self, u, p):
        return (u, p) in self.logins


def make_repo(root: Path, apps: list[dict]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "repository.yaml").write_text("name: Test repo\n")
    for cfg in apps:
        d = root / cfg["slug"]
        d.mkdir()
        (d / "config.yaml").write_text(yaml.safe_dump(cfg))
    return root


@pytest.fixture
def manager(tmp_path: Path) -> Manager:
    settings = Settings(data_dir=tmp_path / "data", arch="amd64",
                        share_dir=tmp_path / "share", ssl_dir=tmp_path / "ssl",
                        media_dir=tmp_path / "nomedia", backup_dir=tmp_path / "nobackup",
                        ha_config_dir=tmp_path / "ha")
    for p in (settings.share_dir, settings.ssl_dir, settings.ha_config_dir):
        p.mkdir(parents=True)
    state = State(settings.state_file)
    store = Store(settings.repos_dir, "amd64")
    url = "https://github.com/example/apps"
    repo = make_repo(tmp_path / "repo", [MOSQUITTO, ZIGBEE])
    store.apps = {a.full_slug: a for a in parse_repository(url, repo)}
    return Manager(settings, state, store, FakeBackend(), FakeHA())
