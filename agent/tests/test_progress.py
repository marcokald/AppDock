"""Download progress of installs and updates."""

from __future__ import annotations

import asyncio

import pytest

from appdock_agent import ha_api
from appdock_agent.manager import AppError
from appdock_agent.progress import PullProgress
from appdock_agent.store import repository_id

MOSQ = f"{repository_id('https://github.com/example/apps')}_mosquitto"


def test_pull_progress_totals():
    p = PullProgress(expected_total=1000)
    p.feed({"status": "Pulling from x", "id": "latest"})
    p.feed({"status": "Pulling fs layer", "id": "a"})
    p.feed({"status": "Already exists", "id": "c"})  # not downloaded, not counted
    p.feed({"status": "Waiting", "id": "b"})
    assert p.snapshot() == {"phase": "downloading", "downloaded": 0, "total": 1000}
    p.feed({"status": "Downloading", "id": "a", "progressDetail": {"current": 100, "total": 400}})
    # Layer b hasn't reported its size yet: the registry's size is the total.
    assert p.snapshot() == {"phase": "downloading", "downloaded": 100, "total": 1000}
    p.feed({"status": "Downloading", "id": "b", "progressDetail": {"current": 50, "total": 500}})
    assert p.snapshot() == {"phase": "downloading", "downloaded": 150, "total": 900}
    p.feed({"status": "Download complete", "id": "a"})
    p.feed({"status": "Extracting", "id": "a", "progressDetail": {"current": 1, "total": 9}})
    assert p.snapshot() == {"phase": "downloading", "downloaded": 450, "total": 900}
    p.feed({"status": "Download complete", "id": "b"})
    assert p.snapshot() == {"phase": "extracting", "downloaded": 900, "total": 900}


def test_pull_progress_without_registry_size():
    p = PullProgress()
    p.feed({"status": "Pulling fs layer", "id": "a"})
    p.feed({"status": "Pulling fs layer", "id": "b"})
    p.feed({"status": "Downloading", "id": "a", "progressDetail": {"current": 5, "total": 10}})
    assert p.snapshot()["total"] is None  # unknown until every layer reports its size
    assert p.snapshot()["downloaded"] == 5


async def test_install_and_update_report_progress(manager):
    seen = []
    pull = manager.backend.pull
    start = manager.backend.start

    async def watched_pull(image, on_progress=None):
        def record(event):
            on_progress(event)
            seen.append(dict(manager.progress[MOSQ]))
        await pull(image, on_progress=record)

    async def watched_start(name):
        seen.append(dict(manager.progress[MOSQ]))
        await start(name)

    manager.backend.pull, manager.backend.start = watched_pull, watched_start
    await manager.install(MOSQ, approved=[])
    assert manager.progress == {}  # cleared when done
    assert {"action": "install", "phase": "downloading", "downloaded": 150, "total": 400,
            "cancellable": True} in seen
    assert {"action": "install", "phase": "extracting", "downloaded": 400, "total": 400,
            "cancellable": True} in seen
    assert seen[-1] == {"action": "install", "phase": "starting", "cancellable": False}

    seen.clear()
    manager.store.apps[MOSQ].config = {**manager.store.apps[MOSQ].config, "version": "9.0.0"}
    await manager.update(MOSQ)
    assert manager.progress == {}
    assert seen and all(s["action"] == "update" and not s["cancellable"] for s in seen)
    assert seen[-1]["phase"] == "starting"


async def test_progress_cleared_when_install_fails(manager):
    async def broken_pull(image, on_progress=None):
        raise RuntimeError("no network")

    manager.backend.pull = broken_pull
    try:
        await manager.install(MOSQ, approved=[])
    except RuntimeError:
        pass
    assert manager.progress == {} and MOSQ not in manager.state.apps


async def test_start_of_installed_app_shows_no_progress(manager):
    await manager.install(MOSQ, approved=[])
    manager.backend.pulled.clear()  # image gone: start pulls it again
    await manager.start(MOSQ)
    assert manager.progress == {}


async def test_progress_endpoint(aiohttp_client, manager):
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    code = app[ha_api.PAIRING_KEY]["code"]
    resp = await client.post("/v1/pair", json={"code": code, "ha_url": "http://ha:8123",
                                               "refresh_token": "r"})
    h = {"Authorization": f"Bearer {(await resp.json())['token']}"}
    resp = await client.get(f"/v1/apps/{MOSQ}/progress", headers=h)
    assert resp.status == 200 and await resp.json() is None
    manager.progress[MOSQ] = {"action": "install", "phase": "downloading",
                              "downloaded": 1, "total": 2}
    resp = await client.get(f"/v1/apps/{MOSQ}/progress", headers=h)
    assert (await resp.json())["downloaded"] == 1


async def _install_until(manager, phase, **install_args):
    """Start installing Mosquitto in the background; return once it reaches phase."""
    task = asyncio.ensure_future(manager.install(MOSQ, approved=[], **install_args))
    for _ in range(200):
        if manager.progress.get(MOSQ, {}).get("phase") == phase:
            return task
        await asyncio.sleep(0.01)
    raise AssertionError(f"install never reached {phase}: {manager.progress}")


async def test_cancel_install_while_downloading(manager):
    stuck = asyncio.Event()

    async def slow_pull(image, on_progress=None):
        on_progress({"status": "Pulling fs layer", "id": "a"})
        on_progress({"status": "Downloading", "id": "a",
                     "progressDetail": {"current": 1, "total": 100}})
        await stuck.wait()  # a download that takes forever

    manager.backend.pull = slow_pull
    task = await _install_until(manager, "downloading")
    await manager.cancel_install(MOSQ)
    assert manager.progress[MOSQ]["phase"] == "cancelling"
    with pytest.raises(AppError, match="cancelled"):
        await task
    assert MOSQ not in manager.state.apps and manager.progress == {}
    assert not manager.backend.containers
    # Nothing left behind: installing again works.
    manager.backend.pull = type(manager.backend).pull.__get__(manager.backend)
    await manager.install(MOSQ, approved=[])
    assert MOSQ in manager.state.apps


async def test_cancel_refused_when_nothing_or_too_late(manager):
    with pytest.raises(AppError, match="isn't being installed"):
        await manager.cancel_install(MOSQ)

    release = asyncio.Event()
    start = manager.backend.start

    async def slow_start(name):
        await release.wait()
        await start(name)

    manager.backend.start = slow_start
    task = await _install_until(manager, "starting")
    with pytest.raises(AppError, match="already being set up"):
        await manager.cancel_install(MOSQ)
    release.set()
    await task
    assert MOSQ in manager.state.apps


async def test_cancel_endpoint(aiohttp_client, manager):
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    code = app[ha_api.PAIRING_KEY]["code"]
    resp = await client.post("/v1/pair", json={"code": code, "ha_url": "http://ha:8123",
                                               "refresh_token": "r"})
    h = {"Authorization": f"Bearer {(await resp.json())['token']}"}
    resp = await client.post(f"/v1/apps/{MOSQ}/cancel", headers=h)
    assert resp.status == 400 and "isn't being installed" in (await resp.json())["message"]

    stuck = asyncio.Event()

    async def slow_pull(image, on_progress=None):
        await stuck.wait()

    manager.backend.pull = slow_pull
    install = asyncio.ensure_future(client.post(f"/v1/apps/{MOSQ}/install", headers=h, json={}))
    for _ in range(200):
        if MOSQ in manager.progress:
            break
        await asyncio.sleep(0.01)
    resp = await client.post(f"/v1/apps/{MOSQ}/cancel", headers=h)
    assert resp.status == 200
    resp = await install
    assert resp.status == 400 and "was cancelled" in (await resp.json())["message"]
