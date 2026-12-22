"""INSTALL_PASSWORD: new apps only with the password, proven by challenge-response."""

from __future__ import annotations

import pytest

from appdock_agent import install_password as ip
from appdock_agent.backups import Backups
from appdock_agent.install_password import InstallPassword, InstallPasswordError, answer, derive_key
from appdock_agent.policy import NewAppsBlocked, requested_permissions
from appdock_agent.store import repository_id

from .conftest import ZIGBEE
from .test_api import _paired
from .test_backups import _fake_ha_backup, _fake_ha_restore

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"
ZIG = f"{REPO_ID}_zigbee2mqtt"


def proof_for(pw: InstallPassword, password: str) -> dict[str, str]:
    """What Home Assistant sends: computed from a fresh challenge, like the integration."""
    c = pw.challenge()
    key = derive_key(password, bytes.fromhex(c["salt"]), c["iterations"])
    return {"nonce": c["nonce"], "proof": answer(key, c["nonce"])}


@pytest.fixture(autouse=True)
def fast_keys(monkeypatch):
    monkeypatch.setattr(ip, "ITERATIONS", 1000)  # keep the tests quick


def _code(err) -> str:
    return err.value.code


def test_right_wrong_reused_and_expired_answers():
    pw = InstallPassword("s3cret")
    pw.check(proof_for(pw, "s3cret"))  # right: passes

    with pytest.raises(InstallPasswordError) as err:
        pw.check(None)
    assert _code(err) == "password_required"
    with pytest.raises(InstallPasswordError) as err:
        pw.check(proof_for(pw, "wrong"))
    assert _code(err) == "password_wrong"

    used = proof_for(pw, "s3cret")
    pw.check(used)
    with pytest.raises(InstallPasswordError):  # a challenge is single use
        pw.check(used)

    late = proof_for(pw, "s3cret")
    pw._challenges[late["nonce"]] = 0  # answered too late
    with pytest.raises(InstallPasswordError):
        pw.check(late)
    with pytest.raises(InstallPasswordError):  # a challenge the agent never handed out
        pw.check({"nonce": "00" * 32, "proof": "11" * 32})


def test_nothing_sent_reveals_the_password():
    pw = InstallPassword("s3cret")
    sent = proof_for(pw, "s3cret")
    assert "s3cret" not in str(sent) and "s3cret" not in str(pw.challenge())
    assert not hasattr(pw, "password")


def test_wrong_passwords_lock_installing(monkeypatch):
    pw = InstallPassword("s3cret")
    for _ in range(ip.FREE_FAILURES):
        with pytest.raises(InstallPasswordError):
            pw.check(proof_for(pw, "guess"))
    with pytest.raises(InstallPasswordError) as err:  # locked: even the right one waits
        pw.check(proof_for(pw, "s3cret"))
    assert _code(err) == "password_locked" and "1 minute" in str(err.value)

    pw._locked_until = 0  # the lock is over
    pw.check(proof_for(pw, "s3cret"))
    assert pw._failures == 0


def test_no_password_set_asks_nothing():
    pw = InstallPassword("")
    assert pw.challenge()["required"] is False
    pw.check(None)


async def test_install_needs_the_password(manager):
    manager.install_password = InstallPassword("s3cret")
    with pytest.raises(InstallPasswordError) as err:
        await manager.install(MOSQ, approved=[])
    assert _code(err) == "password_required" and MOSQ not in manager.state.apps
    with pytest.raises(InstallPasswordError):
        await manager.install(MOSQ, approved=[], password=proof_for(manager.install_password, "x"))
    info = await manager.install(MOSQ, approved=[],
                                 password=proof_for(manager.install_password, "s3cret"))
    assert info["state"] == "started"

    newer = manager.store.apps[MOSQ]  # updates need no password
    newer.config = {**newer.config, "version": "7.0.0"}
    assert (await manager.update(MOSQ))["version"] == "7.0.0"


async def test_allow_install_false_wins_over_the_password(manager):
    manager.install_password = InstallPassword("s3cret")
    manager.settings.allow_install = False
    with pytest.raises(NewAppsBlocked):
        await manager.install(MOSQ, approved=[],
                              password=proof_for(manager.install_password, "s3cret"))
    with pytest.raises(NewAppsBlocked):  # wrong ones aren't even checked or counted
        await manager.install(MOSQ, approved=[], password=proof_for(manager.install_password, "x"))
    assert manager.install_password._failures == 0


async def test_approvals_are_asked_before_the_password(manager):
    manager.install_password = InstallPassword("s3cret")
    with pytest.raises(Exception, match="Approval required"):
        await manager.install(ZIG, approved=[])


async def test_restoring_an_app_that_isnt_installed_needs_the_password(manager, tmp_path):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    mosq, zig = (await b.create(MOSQ))["name"], (await b.create(ZIG))["name"]
    await manager.uninstall(ZIG, remove_data=True)
    manager.install_password = InstallPassword("s3cret")

    await b.restore(mosq, approve=[])  # installed: no password
    with pytest.raises(InstallPasswordError):
        await b.restore(zig, approve=requested_permissions(ZIGBEE))
    await b.restore(zig, approve=requested_permissions(ZIGBEE),
                    password=proof_for(manager.install_password, "s3cret"))
    assert ZIG in manager.state.apps


async def test_a_home_assistant_restore_asks_no_one(manager, tmp_path):
    b = Backups(manager)
    await manager.install(MOSQ, approved=[])
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    await b.snapshot_for_ha()
    archive = _fake_ha_backup(b, tmp_path)
    await b.remove_ha_snapshots()
    await manager.uninstall(ZIG, remove_data=True)
    manager.install_password = InstallPassword("s3cret")

    _fake_ha_restore(b, archive)
    result = await b.check_ha_restore()
    assert result["restored"] == ["Mosquitto broker"]
    assert [f["slug"] for f in result["failed"]] == [ZIG]
    assert "install password" in result["failed"][0]["error"]


async def test_the_api_hands_out_challenges_and_says_what_is_wrong(aiohttp_client, manager):
    client, headers, _ = await _paired(aiohttp_client, manager)
    assert (await (await client.get("/v1/install/challenge", headers=headers)).json())[
        "required"] is False
    manager.install_password = InstallPassword("s3cret")

    resp = await client.post(f"/v1/apps/{MOSQ}/install", json={"approve": []}, headers=headers)
    assert resp.status == 403 and (await resp.json())["error"] == "password_required"

    async def proof(password: str) -> dict:
        c = await (await client.get("/v1/install/challenge", headers=headers)).json()
        key = derive_key(password, bytes.fromhex(c["salt"]), c["iterations"])
        return {"nonce": c["nonce"], "proof": answer(key, c["nonce"])}

    resp = await client.post(f"/v1/apps/{MOSQ}/install", headers=headers,
                             json={"approve": [], "password": await proof("nope")})
    assert resp.status == 403 and (await resp.json())["error"] == "password_wrong"
    resp = await client.post(f"/v1/apps/{MOSQ}/install", headers=headers,
                             json={"approve": [], "password": await proof("s3cret")})
    assert resp.status == 200
    assert (await client.get("/v1/install/challenge")).status == 401  # needs the token


def test_the_agent_keeps_only_the_key(manager):
    from appdock_agent.manager import Manager

    manager.settings.install_password = "s3cret"
    m = Manager(manager.settings, manager.state, manager.store, manager.backend, manager.ha)
    assert m.install_password.enabled and manager.settings.install_password == ""

