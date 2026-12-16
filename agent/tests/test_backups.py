from __future__ import annotations

import json

import pytest

from appdock_agent import ha_api
from appdock_agent.backups import Backups
from appdock_agent.policy import PolicyError, requested_permissions
from appdock_agent.store import repository_id

from .conftest import ZIGBEE

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"
ZIG = f"{REPO_ID}_zigbee2mqtt"


async def test_backup_and_restore(manager):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[], options={"certfile": "a.pem"})
    data = manager.settings.apps_dir / MOSQ
    (data / "db").mkdir()
    (data / "db" / "mosquitto.db").write_text("v1")
    app = manager.store.apps[MOSQ]
    app.config = {**app.config, "backup_exclude": ["*.log"], "backup": "cold"}
    manager.state.apps[MOSQ]["definition"]["config"] = app.config
    (data / "debug.log").write_text("noise")

    created = await b.create(MOSQ)
    assert f"app_{MOSQ}" in manager.backend.running  # cold backup restarted the app
    listing = b.list()
    assert listing[0]["name"] == created["name"] and listing[0]["app_name"] == "Mosquitto broker"

    # Change things, then restore.
    (data / "db" / "mosquitto.db").write_text("v2")
    await manager.set_options(MOSQ, {**manager.state.apps[MOSQ]["options"], "certfile": "b.pem"})
    await b.restore(created["name"], approve=[])
    assert (data / "db" / "mosquitto.db").read_text() == "v1"
    assert not (data / "debug.log").exists()  # excluded from the backup
    assert manager.state.apps[MOSQ]["options"]["certfile"] == "a.pem"
    assert json.loads((data / "options.json").read_text())["certfile"] == "a.pem"


async def test_restore_on_fresh_system_needs_approval(manager):
    b = Backups(manager)
    perms = requested_permissions(ZIGBEE)
    await manager.install(ZIG, approved=perms)
    name = (await b.create(ZIG))["name"]
    await manager.uninstall(ZIG, remove_data=True)
    with pytest.raises(PolicyError):
        await b.restore(name, approve=[])
    info = await b.restore(name, approve=perms)
    assert info["state"] == "started" and "uart" in manager.state.apps[ZIG]["granted"]


async def test_snapshots_for_home_assistant(manager):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    names = await b.snapshot_for_ha()
    assert len(names) == 1 and (b.ha_dir / names[0]).is_file()
    assert {i["location"] for i in b.list()} == {"home_assistant"}
    await b.remove_ha_snapshots()
    assert b.list() == []


async def test_backup_api(aiohttp_client, manager):
    await manager.install(MOSQ, approved=[])
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    token = (await (await client.post("/v1/pair", json={
        "code": app[ha_api.PAIRING_KEY]["code"], "ha_url": "http://ha", "refresh_token": "r"})).json())["token"]
    h = {"Authorization": f"Bearer {token}"}
    name = (await (await client.post(f"/v1/apps/{MOSQ}/backup", headers=h)).json())["name"]
    assert [x["name"] for x in await (await client.get("/v1/backups", headers=h)).json()] == [name]
    info = await (await client.get(f"/v1/backups/{name}", headers=h)).json()
    assert info["installed"] and info["permissions"] == []
    dl = await client.get(f"/v1/backups/{name}/download", headers=h)
    assert dl.status == 200 and (await dl.read())[:2] == b"\x1f\x8b"  # gzip
    assert (await client.get("/v1/backups/..%2Fstate.json", headers=h)).status in (400, 404)
    assert (await client.delete(f"/v1/backups/{name}", headers=h)).status == 200


def _fake_ha_backup(b: Backups, tmp_path):
    """What HA's backup contains: a copy of .appdock/backups."""
    import shutil
    archive = tmp_path / "ha_backup_copy"
    shutil.copytree(b.ha_dir, archive)
    return archive


def _fake_ha_restore(b: Backups, archive):
    import shutil
    shutil.copytree(archive, b.ha_dir, dirs_exist_ok=True)


async def test_ha_restore_works_like_haos(manager, tmp_path):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    data = manager.settings.apps_dir / MOSQ
    (data / "db.txt").write_text("v1")

    await b.snapshot_for_ha()
    assert await b.check_ha_restore() is None  # our own backup in progress: not a restore
    archive = _fake_ha_backup(b, tmp_path)
    await b.remove_ha_snapshots()

    # Later: data changes and another app gets installed.
    (data / "db.txt").write_text("v2")
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))

    _fake_ha_restore(b, archive)
    result = await b.check_ha_restore()
    assert result["restored"] == ["Mosquitto broker"] and result["failed"] == []
    assert result["removed"] == ["Zigbee2MQTT"] and ZIG not in manager.state.apps
    assert (data / "db.txt").read_text() == "v1"
    # The state from before the restore is kept as snapshots.
    before = {i["slug"] for i in b.list() if i["name"].startswith("before-restore_")}
    assert before == {MOSQ, ZIG}
    assert await b.check_ha_restore() is None  # applied once
    assert not (b.ha_dir / "manifest.json").exists()


async def test_ha_restore_reinstalls_with_its_approvals(manager, tmp_path):
    b = Backups(manager)
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    manager.backend.running.discard(f"app_{ZIG}")  # stopped at backup time
    await b.snapshot_for_ha()
    archive = _fake_ha_backup(b, tmp_path)
    await b.remove_ha_snapshots()
    await manager.uninstall(ZIG, remove_data=True)

    _fake_ha_restore(b, archive)
    result = await b.check_ha_restore()
    assert result["restored"] == ["Zigbee2MQTT"]
    assert "uart" in manager.state.apps[ZIG]["granted"]  # no new approval needed
    assert f"app_{ZIG}" not in manager.backend.running  # stays stopped, as in the backup
