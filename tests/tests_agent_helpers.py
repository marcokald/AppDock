"""Reuse the agent's test fakes for the integration test."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_AGENT_TESTS = Path(__file__).resolve().parents[1] / "agent" / "tests" / "conftest.py"
_spec = importlib.util.spec_from_file_location("agent_test_conftest", _AGENT_TESTS)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

from appdock_agent.manager import Manager  # noqa: E402
from appdock_agent.settings import Settings  # noqa: E402
from appdock_agent.state import State  # noqa: E402
from appdock_agent.store import Store, parse_repository, repository_id  # noqa: E402

REPO_URL = "https://github.com/example/apps"
MOSQ = f"{repository_id(REPO_URL)}_mosquitto"
ZIG = f"{repository_id(REPO_URL)}_zigbee2mqtt"


def build_manager(tmp_path: Path) -> Manager:
    settings = Settings(data_dir=tmp_path / "data", arch="amd64",
                        share_dir=tmp_path / "share", ha_config_dir=tmp_path / "ha")
    settings.ha_config_dir.mkdir(parents=True, exist_ok=True)
    state = State(settings.state_file)
    store = Store(settings.repos_dir, "amd64")
    repo = _mod.make_repo(tmp_path / "repo", [_mod.MOSQUITTO, _mod.ZIGBEE])
    store.apps = {a.full_slug: a for a in parse_repository(REPO_URL, repo)}
    return Manager(settings, state, store, _mod.FakeBackend(), _mod.FakeHA())
