from __future__ import annotations

from appdock_agent import registry
from appdock_agent.store import repository_id

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"


def test_parse_reference():
    assert registry.parse_reference("ghcr.io/home-assistant/app-vlc") == ("ghcr.io", "home-assistant/app-vlc")
    assert registry.parse_reference("homeassistant/amd64-addon-x") == ("registry-1.docker.io", "homeassistant/amd64-addon-x")
    assert registry.parse_reference("nginx") == ("registry-1.docker.io", "library/nginx")


async def test_download_size_multi_arch(aiohttp_server):
    from aiohttp import web

    calls = []

    async def manifest(request):
        calls.append(request.match_info["ref"])
        if not request.headers.get("Authorization"):
            return web.Response(status=401, headers={"WWW-Authenticate":
                f'Bearer realm="{request.url.origin()}/token",service="test",scope="repository:a/b:pull"'})
        if request.match_info["ref"] == "1.0":
            return web.json_response({"manifests": [
                {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm64"}},
                {"digest": "sha256:x86", "platform": {"os": "linux", "architecture": "amd64"}}]})
        assert request.match_info["ref"] == "sha256:x86"
        return web.json_response({"config": {"size": 100}, "layers": [{"size": 1000}, {"size": 2000}]})

    async def token(request):
        return web.json_response({"token": "t"})

    app = web.Application()
    app.router.add_get("/v2/a/b/manifests/{ref}", manifest)
    app.router.add_get("/token", token)
    server = await aiohttp_server(app)

    import aiohttp

    async with aiohttp.ClientSession() as session:
        client = registry.RegistryClient(session)
        orig = session._request

        async def rewrite(method, url, *a, **kw):
            url = str(url).replace("https://example.test", str(server.make_url("")).rstrip("/"))
            return await orig(method, url, *a, **kw)

        session._request = rewrite
        size = await client.download_size("example.test/a/b", "1.0", "amd64")
    assert size == 3100 and calls[-1] == "sha256:x86"


async def test_auto_update(manager):
    await manager.install(MOSQ, approved=[])
    newer = manager.store.apps[MOSQ]
    newer.config = {**newer.config, "version": "9.0.0"}
    assert await manager.auto_update() == []  # off by default
    manager.set_auto_update(MOSQ, True)
    assert await manager.auto_update() == [MOSQ]
    assert manager.state.apps[MOSQ]["version"] == "9.0.0"
    assert (await manager.info(MOSQ))["auto_update"] is True


async def test_turning_auto_update_on_updates_right_away(manager):
    """An update that's already known doesn't wait for the next check (every 6 hours)."""
    import asyncio

    await manager.install(MOSQ, approved=[])
    newer = manager.store.apps[MOSQ]
    newer.config = {**newer.config, "version": "9.0.0"}
    manager.set_app_options(MOSQ, auto_update=True)  # the switch on the AppDock page
    for _ in range(50):
        if manager.state.apps[MOSQ]["version"] == "9.0.0" and not manager._background:
            break
        await asyncio.sleep(0.01)
    assert manager.state.apps[MOSQ]["version"] == "9.0.0"
    # Nothing left to do: a second run doesn't update again.
    assert await manager.auto_update() == []


async def test_check_for_updates_runs_automatic_updates(aiohttp_client, manager):
    import asyncio

    from tests.test_api import _paired

    client, h, _ = await _paired(aiohttp_client, manager)
    await manager.install(MOSQ, approved=["auth_api"])
    manager.set_auto_update(MOSQ, True)  # nothing newer yet: nothing happens
    await asyncio.sleep(0)
    assert manager.state.apps[MOSQ]["version"] == "6.5.0"

    async def reload(urls, fetch=True):  # the repository now has a newer version
        app = manager.store.apps[MOSQ]
        app.config = {**app.config, "version": "9.0.0"}

    manager.store.reload = reload
    assert (await client.post("/v1/store/reload", headers=h)).status == 200
    for _ in range(50):
        if manager.state.apps[MOSQ]["version"] == "9.0.0" and not manager._background:
            break
        await asyncio.sleep(0.01)
    assert manager.state.apps[MOSQ]["version"] == "9.0.0"
