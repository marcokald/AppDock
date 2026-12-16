from __future__ import annotations

from appdock_agent import ha_api, supervisor_api
from appdock_agent.store import repository_id

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"
ZIG = f"{REPO_ID}_zigbee2mqtt"


async def _paired(aiohttp_client, manager):
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    code = app[ha_api.PAIRING_KEY]["code"]
    resp = await client.post("/v1/pair", json={"code": code, "ha_url": "http://ha:8123",
                                               "refresh_token": "r"})
    assert resp.status == 200
    token = (await resp.json())["token"]
    return client, {"Authorization": f"Bearer {token}"}, app


async def test_pairing(aiohttp_client, manager):
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    assert (await client.get("/v1/info")).status == 401
    bad = await client.post("/v1/pair", json={"code": "WRONG"})
    assert bad.status == 403
    client, headers, app = await _paired(aiohttp_client, manager)
    assert (await client.get("/v1/info", headers=headers)).status == 200
    assert manager.ha.url == "http://ha:8123"


async def test_pairing_code_rotates_after_failures(aiohttp_client, manager):
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    first = app[ha_api.PAIRING_KEY]["code"]
    for _ in range(ha_api.MAX_PAIRING_ATTEMPTS):
        await client.post("/v1/pair", json={"code": "nope"})
    assert app[ha_api.PAIRING_KEY]["code"] != first


async def test_store_and_install(aiohttp_client, manager):
    client, h, _ = await _paired(aiohttp_client, manager)
    store = await (await client.get("/v1/store", headers=h)).json()
    assert {a["slug"] for a in store} == {MOSQ, ZIG}

    resp = await client.post(f"/v1/apps/{ZIG}/install", headers=h, json={})
    assert resp.status == 403
    assert "uart" in (await resp.json())["message"]

    resp = await client.post(f"/v1/apps/{MOSQ}/install", headers=h,
                             json={"options": {"require_certificate": "nope"}})
    assert resp.status == 400

    resp = await client.post(f"/v1/apps/{MOSQ}/install", headers=h, json={})
    assert resp.status == 200, await resp.text()
    apps = await (await client.get("/v1/apps", headers=h)).json()
    assert apps[0]["state"] == "started"


async def test_supervisor_api(aiohttp_client, manager):
    await manager.install(MOSQ, approved=[])
    await manager.install(ZIG, approved=["privileged:NET_ADMIN", "uart",
                                         "map:homeassistant_config:rw"])
    sup = await aiohttp_client(supervisor_api.create_app(manager))
    mosq = {"Authorization": f"Bearer {manager.state.apps[MOSQ]['token']}"}
    zig = {"X-Supervisor-Token": manager.state.apps[ZIG]["token"]}

    assert (await sup.get("/addons/self/info")).status == 401
    info = await (await sup.get("/addons/self/info", headers=mosq)).json()
    assert info["data"]["slug"] == MOSQ and info["data"]["network"]["1883/tcp"] == 1883
    # Community apps' nginx listens on this address.
    assert info["data"]["ip_address"] == "172.30.32.10"

    opts = await (await sup.get("/addons/self/options/config", headers=mosq)).json()
    assert opts["data"]["certfile"] == "fullchain.pem"

    # Mosquitto provides mqtt; zigbee2mqtt needs it but can't provide it.
    mqtt = {"host": f"{REPO_ID}-mosquitto", "port": 1883, "username": "addons", "password": "x"}
    assert (await sup.post("/services/mqtt", headers=zig, json=mqtt)).status == 403
    assert (await sup.post("/services/mqtt", headers=mosq, json=mqtt)).status == 200
    got = await (await sup.get("/services/mqtt", headers=zig)).json()
    assert got["data"]["host"] == f"{REPO_ID}-mosquitto"

    # Discovery only for services listed in the app's config.
    assert (await sup.post("/discovery", headers=zig, json={"service": "mqtt"})).status == 403
    d = await (await sup.post("/discovery", headers=mosq,
                              json={"service": "mqtt", "config": mqtt})).json()
    assert d["data"]["uuid"] in manager.state.discovery
    # HA (on the host network) gets the published host port, not the app hostname.
    rewritten = await ha_api.rewrite_for_ha(manager, MOSQ, mqtt)
    assert rewritten["host"] == "127.0.0.1" and rewritten["port"] == 1883

    # auth_api: only Mosquitto may validate HA logins.
    assert (await sup.post("/auth", headers=zig,
                           json={"username": "alice", "password": "secret"})).status == 403
    assert (await sup.post("/auth", headers=mosq,
                           json={"username": "alice", "password": "secret"})).status == 200
    assert (await sup.post("/auth", headers=mosq,
                           json={"username": "alice", "password": "bad"})).status == 401

    # No homeassistant_api in either config.
    assert (await sup.get("/core/api/states", headers=mosq)).status == 403
    assert (await sup.get("/addons/other/info", headers=mosq)).status == 404  # not installed
    assert (await sup.get("/os/datadisk/list", headers=mosq)).status == 501


async def test_pairing_picks_reachable_url_and_writes_code_file(aiohttp_client, manager, tmp_path):
    async def no_gateway(network):
        return None

    manager.backend.network_gateway = no_gateway  # only the URLs HA sends
    code_file = tmp_path / "sock" / "pairing_code"
    code_file.parent.mkdir()
    app = ha_api.create_app(manager, pairing_files=[code_file])
    client = await aiohttp_client(app)
    code = code_file.read_text().strip()
    assert code == app[ha_api.PAIRING_KEY]["code"]
    assert oct(code_file.stat().st_mode & 0o777) == "0o600"

    resp = await client.post("/v1/pair", json={
        "code": code, "refresh_token": "r", "ha_urls": ["http://unreachable:8123"]})
    assert resp.status == 400 and (await resp.json())["error"] == "ha_unreachable"
    # The code is still valid after an unreachable URL.
    resp = await client.post("/v1/pair", json={
        "code": code, "refresh_token": "r",
        "ha_urls": ["http://unreachable:8123", "http://192.168.1.5:8123"]})
    body = await resp.json()
    assert resp.status == 200 and body["ha_url"] == "http://192.168.1.5:8123"
    # Paired: the code file is gone, so whoever can see that folder can't take over.
    assert not code_file.exists()
    resp = await client.post("/v1/pair", json={"code": code, "refresh_token": "r",
                                                "ha_urls": ["http://192.168.1.5:8123"]})
    assert resp.status == 403  # single use
    # Re-pairing needs the new code from the log, not from a file.
    new_code = app[ha_api.PAIRING_KEY]["code"]
    assert new_code != code and not code_file.exists()

    # Removing the integration unpairs: the file comes back for a fresh setup.
    h = {"Authorization": f"Bearer {body['token']}"}
    assert (await client.post("/v1/unpair", headers=h)).status == 200
    assert code_file.read_text().strip() == app[ha_api.PAIRING_KEY]["code"]
    assert (await client.get("/v1/apps", headers=h)).status == 401  # old token is dead
    assert (await client.post("/v1/unpair")).status == 401  # needs the token


async def test_paired_agent_removes_stale_code_file_on_start(manager, tmp_path):
    manager.state.data["api_token_hash"] = "x"
    code_file = tmp_path / "pairing_code"
    code_file.write_text("OLD-CODE\n")
    ha_api.create_app(manager, pairing_files=[code_file])
    assert not code_file.exists()


async def test_validate_endpoint(aiohttp_client, manager):
    client, h, _ = await _paired(aiohttp_client, manager)
    ok = await client.post(f"/v1/store/{MOSQ}/validate", headers=h,
                           json={"options": {"debug": "true"}})
    assert (await ok.json())["options"]["debug"] is True
    bad = await client.post(f"/v1/store/{MOSQ}/validate", headers=h,
                            json={"options": {"require_certificate": "maybe"}})
    assert bad.status == 400 and "true or false" in (await bad.json())["message"]


async def test_voice_app_ports_published_on_localhost(manager):
    """Piper-style app: closed port + wyoming discovery -> localhost publish + rewritten uri."""
    from appdock_agent.store import AppDefinition

    cfg = {"name": "Piper", "slug": "piper", "version": "2.0", "arch": ["amd64"],
           "image": "ghcr.io/home-assistant/app-piper", "discovery": ["wyoming"],
           "ports": {"10200/tcp": None}, "options": {}, "schema": False}
    app = AppDefinition("https://github.com/home-assistant/addons", "core",
                        manager.settings.repos_dir, cfg)
    manager.store.apps[app.full_slug] = app
    await manager.install("core_piper", approved=[])
    spec = manager.backend.containers["app_core_piper"]
    assert spec["HostConfig"]["PortBindings"]["10200/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": ""}]
    out = await ha_api.rewrite_for_ha(manager, "core_piper", {"uri": "tcp://core-piper:10200"})
    assert out == {"uri": "tcp://127.0.0.1:49153"}


def test_cpu_requirement(monkeypatch):
    from appdock_agent import store

    monkeypatch.setattr(store, "_CPU_FLAGS", {"sse4_2"})
    app = store.AppDefinition("u", "core", store.Path("/x"),
                              {"slug": "piper", "version": "1", "name": "Piper",
                               "arch": ["amd64"], "image": "img"})
    assert "AVX" in app.unsupported_reason("amd64")
    monkeypatch.setattr(store, "_CPU_FLAGS", {"avx", "sse4_2"})
    assert app.unsupported_reason("amd64") is None


async def test_app_list_while_apps_change(aiohttp_client, manager):
    """An install finishing while the list is being built doesn't break the list."""
    client, h, _ = await _paired(aiohttp_client, manager)
    await manager.install(MOSQ, approved=[])
    real_info = manager.info

    async def info_while_installing(slug):
        manager.state.apps.setdefault(ZIG, dict(manager.state.apps[MOSQ]))  # appears mid-way
        manager.state.apps.pop("gone", None)
        return await real_info(slug)

    manager.info = info_while_installing
    resp = await client.get("/v1/apps", headers=h)
    assert resp.status == 200, await resp.text()
    assert [a["slug"] for a in await resp.json()] == [MOSQ]


async def test_pairing_falls_back_to_the_app_network_gateway(aiohttp_client, manager):
    """Without extra_hosts, HA is still reachable through the app network's gateway."""
    app = ha_api.create_app(manager)
    client = await aiohttp_client(app)
    resp = await client.post("/v1/pair", json={
        "code": app[ha_api.PAIRING_KEY]["code"], "refresh_token": "r",
        "ha_urls": ["http://unreachable.host.docker.internal:8124"]})
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["ha_url"] == "http://172.30.32.1:8124"


async def test_time_zone_from_home_assistant(aiohttp_client, manager, monkeypatch):
    client, h, _ = await _paired(aiohttp_client, manager)
    monkeypatch.delenv("TZ", raising=False)
    resp = await client.post("/v1/host", headers=h, json={"time_zone": "Europe/Amsterdam"})
    assert resp.status == 200
    assert manager.settings.timezone == "Europe/Amsterdam"
    assert manager.state.data["ha"]["time_zone"] == "Europe/Amsterdam"
    # TZ set on the agent wins.
    monkeypatch.setenv("TZ", "UTC")
    manager.settings.timezone = "UTC"
    await client.post("/v1/host", headers=h, json={"time_zone": "Asia/Tokyo"})
    assert manager.settings.timezone == "UTC"
