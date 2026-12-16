from __future__ import annotations

import aiohttp
from aiohttp import web

from appdock_agent import ha_api, supervisor_api
from appdock_agent.policy import requested_permissions
from appdock_agent.store import repository_id

from .conftest import ZIGBEE

REPO_ID = repository_id("https://github.com/example/apps")
ZIG = f"{REPO_ID}_zigbee2mqtt"
MOSQ = f"{REPO_ID}_mosquitto"


def fake_app_ui() -> web.Application:
    async def index(request):
        return web.Response(
            text=f"<html>Z2M at {request.headers.get('X-Ingress-Path')} "
                 f"q={request.query.get('q')}</html>",
            content_type="text/html", headers={"Set-Cookie": "z2m=1; Path=/"})

    async def big(request):
        resp = web.StreamResponse()
        await resp.prepare(request)
        for _ in range(5):
            await resp.write(b"x" * 1024 * 1024)
        return resp

    async def echo(request):
        return web.Response(body=await request.read(), status=201)

    async def redirect(request):
        raise web.HTTPFound("/next")

    async def ws(request):
        sock = web.WebSocketResponse(protocols=["z2m"])
        await sock.prepare(request)
        async for msg in sock:
            await sock.send_str("echo:" + msg.data)
        return sock

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/big", big)
    app.router.add_post("/echo", echo)
    app.router.add_get("/redirect", redirect)
    app.router.add_get("/api", ws)
    return app


async def test_ingress_proxy(aiohttp_client, aiohttp_server, manager, monkeypatch):
    upstream = await aiohttp_server(fake_app_ui())
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    await manager.install(MOSQ, approved=[])
    monkeypatch.setattr(manager, "ingress_target", lambda slug: str(upstream.make_url("")).rstrip("/"))

    info = await manager.info(ZIG)
    ingress = info["ingress"]
    assert ingress["port"] == 8099 and ingress["panel_icon"] == "mdi:zigbee"
    assert ingress["entry"] == f"/api/appdock/ingress/{ingress['token']}"
    assert (await manager.info(MOSQ))["ingress"] is None

    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    code = app[ha_api.PAIRING_KEY]["code"]
    token = (await (await client.post("/v1/pair", json={
        "code": code, "ha_url": "http://ha:8123", "refresh_token": "r"})).json())["token"]
    h = {"Authorization": f"Bearer {token}", "X-Ingress-Path": ingress["entry"]}
    base = f"/v1/ingress/{ingress['token']}"

    # No token -> 401, wrong ingress token -> 404
    assert (await client.get(f"{base}/")).status == 401
    assert (await client.get("/v1/ingress/nope/", headers=h)).status == 404

    resp = await client.get(f"{base}/?q=1", headers=h)
    text = await resp.text()
    assert resp.status == 200 and ingress["entry"] in text and "q=1" in text
    assert resp.headers["Set-Cookie"].startswith("z2m=1")

    resp = await client.get(f"{base}/big", headers=h)
    assert len(await resp.read()) == 5 * 1024 * 1024

    resp = await client.post(f"{base}/echo", headers=h, data=b"payload" * 1000)
    assert resp.status == 201 and await resp.read() == b"payload" * 1000

    resp = await client.get(f"{base}/redirect", headers=h, allow_redirects=False)
    assert resp.status == 302 and resp.headers["Location"] == "/next"

    async with client.ws_connect(f"{base}/api", headers=h, protocols=["z2m"]) as ws:
        assert ws.protocol == "z2m"
        await ws.send_str("hi")
        assert (await ws.receive_str()) == "echo:hi"


async def test_ingress_info_for_app(aiohttp_client, manager):
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    sup = await aiohttp_client(supervisor_api.create_app(manager))
    hdr = {"Authorization": f"Bearer {manager.state.apps[ZIG]['token']}"}
    data = (await (await sup.get("/addons/self/info", headers=hdr)).json())["data"]
    assert data["ingress"] is True and data["ingress_port"] == 8099
    assert data["ingress_entry"].startswith("/api/appdock/ingress/")
    assert data["ingress_url"] == data["ingress_entry"] + "/"


async def test_unreachable_ui_shows_status_page(aiohttp_client, manager, monkeypatch):
    await manager.install(ZIG, approved=requested_permissions(ZIGBEE))
    monkeypatch.setattr(manager, "ingress_target", lambda slug: "http://127.0.0.1:9")
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    token = (await (await client.post("/v1/pair", json={
        "code": app[ha_api.PAIRING_KEY]["code"], "ha_url": "http://ha", "refresh_token": "r"})).json())["token"]
    tok = manager.state.apps[ZIG]["ingress_token"]
    name = f"app_{ZIG}"

    async def page(admin=True):
        hdr = {"Authorization": f"Bearer {token}", "X-AppDock-Admin": "1" if admin else "0"}
        resp = await client.get(f"/v1/ingress/{tok}/", headers=hdr)
        assert resp.status == 503 and resp.content_type == "text/html"
        return resp.headers["X-AppDock-Status"], await resp.text()

    manager.backend.uptimes[name] = 5          # just started
    kind, text = await page()
    assert kind == "starting" and "Zigbee2MQTT is starting" in text

    manager.backend.uptimes[name] = 600        # running for a while, still no answer
    kind, text = await page()
    assert kind == "not_responding" and "Last log lines" in text
    kind, text = await page(admin=False)
    assert "Last log lines" not in text        # logs only for admins

    manager.backend.running.discard(name)      # stopped on its own: watchdog restarts it
    assert (await page())[0] == "restarting"
    manager.state.apps[ZIG]["user_stopped"] = True
    kind, text = await page()
    assert kind == "stopped" and 'id="start"' in text
    assert 'id="start"' not in (await page(admin=False))[1]
    manager.state.apps[ZIG]["user_stopped"] = False
    import time
    manager._crashes[ZIG] = [time.monotonic()] * 6
    assert (await page())[0] == "crashed"

    # A websocket can't show a page.
    ws = await client.get(f"/v1/ingress/{tok}/api", headers={
        "Authorization": f"Bearer {token}", "Upgrade": "websocket", "Connection": "Upgrade",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version": "13"})
    assert ws.status == 502


def test_status_page_escapes():
    from appdock_agent.status_page import render
    text = render("stopped", name="<b>x</b>", slug="a</script>", admin=True, log="<i>")
    assert "<b>x</b>" not in text and "a</script>" not in text


async def test_missing_containers_are_recreated(manager):
    await manager.install(MOSQ, approved=[])
    manager.backend.containers.clear()
    manager.backend.running.clear()
    await manager.ensure_containers()
    assert f"app_{MOSQ}" in manager.backend.running
