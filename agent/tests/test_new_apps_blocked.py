"""ALLOW_INSTALL=false: no new apps, but installed ones keep working and updating."""

from __future__ import annotations

import pytest

from appdock_agent.backups import Backups
from appdock_agent.policy import PolicyError, requested_permissions
from appdock_agent.store import repository_id

from .conftest import ZIGBEE
from .test_api import _paired
from .test_backups import _fake_ha_backup, _fake_ha_restore

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"
ZIG = f"{REPO_ID}_zigbee2mqtt"


async def test_no_new_apps_but_updates_still_work(manager):
    await manager.install(MOSQ, approved=[])
    manager.settings.allow_install = False

    with pytest.raises(PolicyError, match="ALLOW_INSTALL=false"):
        await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    assert ZIG not in manager.state.apps and f"app_{ZIG}" not in manager.backend.containers

    newer = manager.store.apps[MOSQ]
    newer.config = {**newer.config, "version": "7.0.0"}
    assert (await manager.update(MOSQ))["version"] == "7.0.0"
    await manager.stop(MOSQ)
    await manager.user_start(MOSQ)
    await manager.uninstall(MOSQ, remove_data=True)
    with pytest.raises(PolicyError, match="ALLOW_INSTALL=false"):  # and it can't come back
        await manager.install(MOSQ, approved=[])


async def test_a_backup_restores_only_installed_apps(manager):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    mosq_backup = (await b.create(MOSQ))["name"]
    zig_backup = (await b.create(ZIG))["name"]
    await manager.uninstall(ZIG, remove_data=True)
    manager.settings.allow_install = False

    await b.restore(mosq_backup, approve=[])  # installed: restored as usual
    with pytest.raises(PolicyError, match="ALLOW_INSTALL=false"):  # would install it
        await b.restore(zig_backup, approve=requested_permissions(ZIGBEE))
    assert ZIG not in manager.state.apps


async def test_a_home_assistant_restore_doesnt_bring_back_removed_apps(manager, tmp_path):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    await b.snapshot_for_ha()
    archive = _fake_ha_backup(b, tmp_path)
    await b.remove_ha_snapshots()
    await manager.uninstall(ZIG, remove_data=True)
    manager.settings.allow_install = False

    _fake_ha_restore(b, archive)
    result = await b.check_ha_restore()
    assert result["restored"] == ["Mosquitto broker"]
    assert [f["slug"] for f in result["failed"]] == [ZIG]
    assert "ALLOW_INSTALL=false" in result["failed"][0]["error"]
    assert ZIG not in manager.state.apps


async def test_the_api_says_why(aiohttp_client, manager):
    client, headers, _ = await _paired(aiohttp_client, manager)
    manager.settings.allow_install = False
    resp = await client.post(f"/v1/apps/{MOSQ}/install", json={"approve": []}, headers=headers)
    assert resp.status == 403
    body = await resp.json()
    assert body["error"] == "new_apps_blocked" and "ALLOW_INSTALL=false" in body["message"]
