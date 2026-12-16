from __future__ import annotations

from appdock_agent import supervisor_api
from appdock_agent.store import AppDefinition, parse_repository, repository_id

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ = f"{REPO_ID}_mosquitto"


def _local_app(manager, tmp_path, **extra):
    folder = manager.settings.local_apps_dir / "myapp"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text(
        "name: My app\nslug: myapp\nversion: '1.0'\narch: [amd64]\n"
        "hassio_api: true\nhassio_role: manager\noptions: {}\nschema: false\n")
    (folder / "Dockerfile").write_text("ARG BUILD_FROM\nFROM $BUILD_FROM\n")
    (folder / "build.yaml").write_text("build_from:\n  amd64: ghcr.io/home-assistant/amd64-base:latest\nargs:\n  FOO: bar\n")
    app = parse_repository("local", manager.settings.local_apps_dir)[0]
    manager.store.apps[app.full_slug] = app
    return app


async def test_local_app_is_built(manager, tmp_path):
    built = []

    async def image_exists(tag):
        return bool(built)

    async def build(path, tag, args):
        built.append((path.name, tag, args))

    manager.backend.image_exists = image_exists
    manager.backend.build = build
    app = _local_app(manager, tmp_path)
    assert app.full_slug == "local_myapp" and app.source == "Local"
    assert app.unsupported_reason("amd64") is None
    await manager.install("local_myapp", approved=["hassio_role:manager"])
    assert built == [("myapp", "local/amd64-app-myapp:1.0", {
        "BUILD_ARCH": "amd64", "BUILD_VERSION": "1.0",
        "BUILD_FROM": "ghcr.io/home-assistant/amd64-base:latest", "FOO": "bar"})]
    assert manager.backend.pulled == []  # local images are never pulled
    await manager.restart("local_myapp")
    assert len(built) == 1  # existing image reused


async def test_supervisor_extras(aiohttp_client, manager, tmp_path):
    async def image_exists(tag):
        return True

    manager.backend.image_exists = image_exists
    _local_app(manager, tmp_path)
    await manager.install(MOSQ, approved=[])
    await manager.install("local_myapp", approved=["hassio_role:manager"])
    manager.state.data["ha"]["host_ip"] = "192.168.1.20"
    manager.ha.url = "http://ha:8123"
    sup = await aiohttp_client(supervisor_api.create_app(manager))
    mgr = {"Authorization": f"Bearer {manager.state.apps['local_myapp']['token']}"}
    plain = {"Authorization": f"Bearer {manager.state.apps[MOSQ]['token']}"}

    net = (await (await sup.get("/network/info", headers=plain)).json())["data"]
    assert net["interfaces"][0]["ipv4"]["address"] == ["192.168.1.20/24"]
    default = (await (await sup.get("/network/interface/default/info", headers=plain)).json())["data"]
    assert default["ipv4"]["address"] == ["192.168.1.20/24"]  # bashio::network.ipv4_address
    info = (await (await sup.get("/info", headers=plain)).json())["data"]
    assert info["homeassistant"] == "2026.12.2"  # shown in every app's startup banner
    for path in ("/resolution/info", "/audio/info", "/hardware/info", "/available_updates"):
        assert (await sup.get(path, headers=plain)).status == 200, path

    # Every app may read another app's info; only manager apps may list or control apps.
    assert (await sup.get(f"/addons/{MOSQ}/info", headers=plain)).status == 200
    assert (await sup.get("/addons", headers=plain)).status == 403
    apps = (await (await sup.get("/addons", headers=mgr)).json())["data"]["addons"]
    assert {a["slug"] for a in apps} == {MOSQ, "local_myapp"}
    store = (await (await sup.get("/store/addons", headers=mgr)).json())["data"]["addons"]
    assert {a["slug"] for a in store if a["installed"]} == {MOSQ, "local_myapp"}  # bashio::apps
    assert (await sup.post(f"/addons/{MOSQ}/stop", headers=plain)).status == 403
    assert (await sup.post(f"/addons/{MOSQ}/stop", headers=mgr)).status == 200
    assert f"app_{MOSQ}" not in manager.backend.running


async def test_host_interfaces_from_home_assistant(aiohttp_client, manager):
    """AdGuard (host network) reads all interfaces and binds to their addresses."""
    await manager.install(MOSQ, approved=[])
    manager.state.data["ha"]["adapters"] = [
        {"name": "lo", "enabled": False, "default": False, "ipv4": [{"address": "127.0.0.1", "network_prefix": 8}], "ipv6": []},
        {"name": "enp3s0", "enabled": True, "default": True,
         "ipv4": [{"address": "192.168.1.20", "network_prefix": 24}],
         "ipv6": [{"address": "fd00::20", "network_prefix": 64}]},
        {"name": "wlp2s0", "enabled": True, "default": False,
         "ipv4": [{"address": "192.168.1.21", "network_prefix": 24}], "ipv6": []},
    ]
    sup = await aiohttp_client(supervisor_api.create_app(manager))
    h = {"Authorization": f"Bearer {manager.state.apps[MOSQ]['token']}"}
    net = (await (await sup.get("/network/info", headers=h)).json())["data"]
    assert [i["interface"] for i in net["interfaces"]] == ["enp3s0", "wlp2s0"]
    wifi = (await (await sup.get("/network/interface/wlp2s0/info", headers=h)).json())["data"]
    assert wifi["type"] == "wireless" and wifi["ipv4"]["address"] == ["192.168.1.21/24"]
    default = (await (await sup.get("/network/interface/default/info", headers=h)).json())["data"]
    assert default["interface"] == "enp3s0" and default["ipv6"]["address"] == ["fd00::20/64"]


def test_missing_ssl_certificate_warning(tmp_path):
    from appdock_agent.manager import Manager
    from appdock_agent.settings import Settings

    settings = Settings(ssl_dir=tmp_path)
    m = Manager.__new__(Manager)
    m.settings = settings
    opts = {"ssl": True, "certfile": "fullchain.pem"}
    assert any("certificate missing" in w for w in m.warnings({}, opts))
    assert not m.warnings({}, {**opts, "ssl": False})
    (tmp_path / "fullchain.pem").write_text("x")
    assert not m.warnings({}, opts)
