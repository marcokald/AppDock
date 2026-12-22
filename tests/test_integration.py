"""End-to-end tests: the real HA integration talking to the real agent API over a socket.

Docker and git are replaced by fakes; everything between HA and the agent is real.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web

from homeassistant import config_entries
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from appdock_agent import ha_api  # noqa: E402

from custom_components.appdock.const import DOMAIN  # noqa: E402

from .tests_agent_helpers import MOSQ, ZIG, build_manager  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def agent(tmp_path):
    import pytest_socket

    # HA's test plugin only allows 127.0.0.1; the agent API is a Unix socket.
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    manager = build_manager(tmp_path)
    sock_dir = tmp_path / "config" / ".appdock"
    sock_dir.mkdir(parents=True)
    app = ha_api.create_app(manager, pairing_files=[sock_dir / "pairing_code"])
    runner = web.AppRunner(app)
    await runner.setup()
    sock = str(sock_dir / "agent.sock")
    await web.UnixSite(runner, sock).start()
    with patch("custom_components.appdock.config_flow.SOCKET_CANDIDATES",
               ["/nonexistent/agent.sock", sock]):
        yield manager, app, sock
    await runner.cleanup()


async def _setup(hass: HomeAssistant) -> config_entries.ConfigEntry:
    """Zero-config pairing: the agent is found and the code is read from its file."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "confirm"
    assert result["data_schema"].schema == {}  # nothing to fill in
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    return result["result"]


async def test_one_click_pairing(hass: HomeAssistant, agent) -> None:
    manager, _, _ = agent
    entry = await _setup(hass)
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert manager.ha.url  # the agent picked a reachable URL
    users = [u for u in await hass.auth.async_get_users() if u.name == "AppDock agent"]
    assert len(users) == 1
    code_file = Path(entry.data["socket_path"]).parent / "pairing_code"
    assert not code_file.exists()  # paired: no code lying around

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not [u for u in await hass.auth.async_get_users() if u.name == "AppDock agent"]
    # Unpaired: a new setup works with one click again.
    assert "api_token_hash" not in manager.state.data and code_file.exists()
    entry = await _setup(hass)
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_manual_pairing_and_unreachable_ha(hass: HomeAssistant, agent) -> None:
    manager, app, sock = agent
    with patch("custom_components.appdock.config_flow.SOCKET_CANDIDATES", ["/nope"]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["step_id"] == "manual"
    form = {"socket_path": sock, "pairing_code": "WRONG"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)
    assert result["errors"] == {"base": "invalid_code"}
    form["pairing_code"] = app[ha_api.PAIRING_KEY]["code"]
    form["ha_url"] = "http://unreachable:8123"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)
    assert result["errors"] == {"base": "ha_unreachable"}
    form["ha_url"] = "http://192.168.1.10:8123"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert manager.ha.url == "http://192.168.1.10:8123"
    users = [u for u in await hass.auth.async_get_users() if u.name == "AppDock agent"]
    assert len(users) == 1  # failed attempts cleaned up after themselves


async def test_add_app_opens_the_appdock_page(hass: HomeAssistant, agent, hass_ws_client) -> None:
    """"Add app" and "Reconfigure" hand over to the AppDock page, which finishes them."""
    manager, _, _ = agent
    entry = await _setup(hass)
    subflows = hass.config_entries.subentries
    ws = await hass_ws_client(hass)

    async def call(msg_id: int, **msg) -> dict:
        await ws.send_json({"id": msg_id, **msg})
        return await ws.receive_json()

    # --- "Add app" opens the app store on the AppDock page ...
    result = await subflows.async_init((entry.entry_id, "app"), context={"source": "user"})
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    flow_id = result["flow_id"]
    assert result["url"] == f"/appdock?tab=store&flow={flow_id}"

    # ... which installs the app and then finishes the flow.
    res = await call(1, type="appdock/install", slug=MOSQ, approve=[], options={
        "logins": [{"username": "tester", "password": "pw"}], "require_certificate": False,
        "certfile": "fullchain.pem"})
    assert res["success"], res
    res = await call(2, type="appdock/flow_done", flow_id=flow_id, slug=MOSQ)
    assert res["result"] == {"done": True}
    await hass.async_block_till_done()
    result = await subflows.async_configure(flow_id)  # what HA's dialog does next
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "app_installed"
    assert result["description_placeholders"] == {"app": "Mosquitto broker"}
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    sub_id = next(s for s, sub in entry.subentries.items() if sub.data["slug"] == MOSQ)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, MOSQ), entry.entry_id)
    assert device.config_subentry_id == sub_id

    # A closed dialog, or a flow that isn't AppDock's, is ignored.
    res = await call(3, type="appdock/flow_done", flow_id=flow_id, slug=MOSQ)
    assert res["result"] == {"done": False}

    # --- "Reconfigure" opens the app's Configuration tab, and closes once saved.
    result = await subflows.async_init(
        (entry.entry_id, "app"),
        context={"source": config_entries.SOURCE_RECONFIGURE, "subentry_id": sub_id})
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"] == f"/appdock?app={MOSQ}&tab=configuration&flow={result['flow_id']}"
    assert result["description_placeholders"] == {"app": "Mosquitto broker"}
    res = await call(4, type="appdock/flow_done", flow_id=result["flow_id"], slug=MOSQ)
    assert res["result"] == {"done": True}
    result = await subflows.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"

    # --- Deleting the entry uninstalls the app and removes its device
    hass.config_entries.async_remove_subentry(entry, sub_id)
    await hass.async_block_till_done()
    assert MOSQ not in manager.state.apps
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, MOSQ), entry.entry_id) is None


async def test_actions_and_discovery(hass: HomeAssistant, agent) -> None:
    manager, _, _ = agent
    entry = await _setup(hass)

    store = await hass.services.async_call(DOMAIN, "list_store", {}, blocking=True,
                                           return_response=True)
    assert {a["slug"] for a in store["apps"]} == {MOSQ, ZIG}
    with pytest.raises(ServiceValidationError, match="uart"):
        await hass.services.async_call(DOMAIN, "install", {"slug": ZIG}, blocking=True)

    # Installing through an action also adds the app to the integration page.
    await hass.services.async_call(DOMAIN, "install", {"slug": MOSQ}, blocking=True)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert [s.data["slug"] for s in entry.subentries.values()] == [MOSQ]
    assert hass.states.get("switch.mosquitto_broker_running").state == "on"

    await hass.services.async_call("switch", "turn_off",
                                   {"entity_id": "switch.mosquitto_broker_running"}, blocking=True)
    assert hass.states.get("switch.mosquitto_broker_running").state == "off"

    # Mosquitto announces MQTT discovery -> HA starts the MQTT config flow.
    uid = uuid.uuid4().hex
    manager.state.discovery[uid] = {
        "uuid": uid, "addon": MOSQ, "service": "mqtt",
        "config": {"host": MOSQ.replace("_", "-"), "port": 1883, "username": "addons",
                   "password": "pw", "protocol": "3.1.1", "ssl": False},
    }
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)  # discovery waits for HA to start
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    flows = [f for f in hass.config_entries.flow.async_progress() if f["handler"] == "mqtt"]
    assert flows and flows[0]["step_id"] == "hassio_confirm"
    with patch("homeassistant.components.mqtt.config_flow.try_connection", return_value=True), \
         patch("homeassistant.components.mqtt.async_setup_entry", return_value=True):
        done = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert done["title"] == "Mosquitto broker"
    assert done["data"]["broker"] == "127.0.0.1" and done["data"]["port"] == 1883

    logs = await hass.services.async_call(DOMAIN, "logs", {"slug": MOSQ}, blocking=True,
                                          return_response=True)
    assert "logs of" in logs["logs"]

    await hass.services.async_call(DOMAIN, "uninstall", {"slug": MOSQ}, blocking=True)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert not entry.subentries
    assert hass.states.get("switch.mosquitto_broker_running") is None


async def test_app_ui_through_home_assistant(
    hass: HomeAssistant, agent, hass_client, hass_client_no_auth
) -> None:
    """Sidebar panel + session cookie + proxy through HA and the agent to the app."""
    import pytest_socket

    manager, _, _ = agent
    # The HTTP client fixtures reset the socket rules; allow the agent socket again.
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)

    async def index(request):
        return web.Response(text=f"UI base={request.headers.get('X-Ingress-Path')} "
                                 f"user={request.headers.get('X-Remote-User-Name')} "
                                 f"cookies={request.headers.get('Cookie')}",
                            content_type="text/html")

    async def ws(request):
        sock = web.WebSocketResponse()
        await sock.prepare(request)
        async for msg in sock:
            await sock.send_str("echo:" + msg.data)
        return sock

    upstream = web.Application()
    upstream.router.add_get("/", index)
    upstream.router.add_get("/api", ws)
    runner = web.AppRunner(upstream)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    manager.ingress_target = lambda slug: f"http://127.0.0.1:{port}"

    from appdock_agent.policy import requested_permissions
    await manager.install(ZIG, approved=requested_permissions(manager.store.apps[ZIG].config))
    entry = await _setup(hass)

    panels = hass.data["frontend_panels"]
    url = "app-" + ZIG.replace("_", "-")
    assert panels[url].config["slug"] == ZIG and panels[url].require_admin
    assert panels[url].sidebar_icon == "mdi:zigbee"
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, ZIG), entry.entry_id)
    assert device.configuration_url == f"homeassistant://{url}"

    token = manager.state.apps[ZIG]["ingress_token"]
    path = f"/api/appdock/ingress/{token}/"

    # Without a session: refused.
    anon = await hass_client_no_auth()
    assert (await anon.get(path)).status == 401
    assert (await anon.post("/api/appdock/ingress_session", json={"slug": ZIG})).status == 401

    client = await hass_client()
    resp = await client.post("/api/appdock/ingress_session", json={"slug": ZIG})
    assert resp.status == 200 and (await resp.json())["path"] == path
    assert "HttpOnly" in resp.headers["Set-Cookie"]

    client.session.cookie_jar.update_cookies({"other": "1"})
    resp = await client.get(path)
    text = await resp.text()
    assert resp.status == 200
    assert f"base=/api/appdock/ingress/{token}" in text
    assert "appdock_ingress" not in text  # the session cookie never reaches the app

    async with client.ws_connect(path + "api") as sock:
        await sock.send_str("hi")
        assert await sock.receive_str() == "echo:hi"

    # Uninstalling removes the panel.
    await hass.services.async_call(DOMAIN, "uninstall", {"slug": ZIG}, blocking=True)
    await hass.async_block_till_done()
    assert url not in hass.data["frontend_panels"]
    await runner.cleanup()


async def test_apps_page(hass: HomeAssistant, agent, hass_ws_client, hass_client) -> None:
    """The "Apps" sidebar page and its websocket commands."""
    import pytest_socket

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    await manager.install(MOSQ, approved=[])
    await _setup(hass)

    panel = hass.data["frontend_panels"]["appdock"]
    assert panel.sidebar_title == "AppDock" and panel.require_admin
    client = await hass_client()
    resp = await client.get("/appdock_static/apps.js")
    assert resp.status == 200 and "appdock-manager" in await resp.text()
    # The page's ES modules resolve relative to the (versioned) module URL.
    module_url = panel.config["_panel_custom"]["module_url"]
    assert "/v" in module_url and module_url.endswith("/apps.js")
    base = module_url.rsplit("/", 1)[0]
    frontend = Path(__file__).parents[1] / "custom_components/appdock/frontend"
    modules = ["apps.js"] + [f"manager/{p.name}" for p in (frontend / "manager").glob("*.js")]
    assert len(modules) > 5
    for name in modules:
        resp = await client.get(f"{base}/{name}")
        assert resp.status == 200, name
        assert resp.content_type in ("application/javascript", "text/javascript"), name

    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "appdock/list"})
    msg = await ws.receive_json()
    assert msg["success"], msg
    apps = msg["result"]["apps"]
    assert [a["name"] for a in apps] == ["Mosquitto broker"] and apps[0]["state"] == "started"

    await ws.send_json({"id": 2, "type": "appdock/action", "slug": MOSQ, "action": "stop"})
    assert (await ws.receive_json())["success"]
    await ws.send_json({"id": 3, "type": "appdock/list"})
    assert (await ws.receive_json())["result"]["apps"][0]["state"] == "stopped"

    await ws.send_json({"id": 4, "type": "appdock/logs", "slug": MOSQ})
    assert "logs of" in (await ws.receive_json())["result"]["logs"]

    # Download progress, polled by the page during an install or update.
    await ws.send_json({"id": 5, "type": "appdock/progress", "slug": MOSQ})
    msg = await ws.receive_json()
    assert msg["success"] and msg["result"] is None  # nothing running
    manager.progress[MOSQ] = {"action": "update", "phase": "downloading",
                              "downloaded": 10, "total": 40}
    await ws.send_json({"id": 6, "type": "appdock/progress", "slug": MOSQ})
    assert (await ws.receive_json())["result"] == manager.progress[MOSQ]
    manager.progress.clear()

    # Cancelling when nothing is being installed is refused with the agent's message.
    await ws.send_json({"id": 7, "type": "appdock/cancel_install", "slug": MOSQ})
    msg = await ws.receive_json()
    assert not msg["success"] and "isn't being installed" in msg["error"]["message"]


async def test_store_page_commands(hass: HomeAssistant, agent, hass_ws_client, hass_client_no_auth) -> None:
    import pytest_socket

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    await _setup(hass)
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "appdock/store"})
    res = (await ws.receive_json())["result"]
    zig = next(a for a in res["apps"] if a["slug"] == ZIG)
    assert "serial ports" in " ".join(zig["permissions_text"]) and res["disk_free_mb"] > 0

    await ws.send_json({"id": 2, "type": "appdock/details", "slug": MOSQ})
    assert (await ws.receive_json())["result"]["name"] == "Mosquitto broker"

    # One-click install: refused without approvals, works with them, shows up as an entry.
    await ws.send_json({"id": 3, "type": "appdock/install", "slug": ZIG})
    err = await ws.receive_json()
    assert not err["success"] and "uart" in err["error"]["message"]
    await ws.send_json({"id": 4, "type": "appdock/install", "slug": ZIG,
                        "approve": zig["permissions"]})
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert [s.data["slug"] for s in entry.subentries.values()] == [ZIG]

    # Icons are served without login (public repo pictures); unknown -> 404.
    anon = await hass_client_no_auth()
    assert (await anon.get("/api/appdock/icon/nope")).status == 404


async def test_install_a_specific_version(hass: HomeAssistant, agent, hass_ws_client) -> None:
    import pytest_socket

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)

    class Registry:  # the registry has 6.5.0 and 6.4.3, and 6.4.2 only for other arches
        async def tags(self, image):
            return ["latest", "6.5.0", "6.4.3", "6.4.2"]

        async def download_size(self, image, tag, arch):
            if tag == "6.4.2":
                raise RuntimeError("no amd64 image")
            return 1

    manager.registry = Registry()
    manager.store.apps[MOSQ].config["image"] = "ghcr.io/example/mosquitto"  # all arches
    await _setup(hass)
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "appdock/versions", "slug": MOSQ})
    assert (await ws.receive_json())["result"] == {"versions": ["6.5.0", "6.4.3"]}

    await ws.send_json({"id": 2, "type": "appdock/install", "slug": MOSQ, "approve": ["auth_api"],
                        "version": "6.4.2"})
    err = await ws.receive_json()
    assert not err["success"] and "can't be installed" in err["error"]["message"]
    await ws.send_json({"id": 3, "type": "appdock/install", "slug": MOSQ, "approve": ["auth_api"],
                        "version": "6.4.3"})
    assert (await ws.receive_json())["success"]
    assert manager.state.apps[MOSQ]["version"] == "6.4.3"


async def test_backups_through_home_assistant(hass: HomeAssistant, agent, hass_ws_client, hass_client) -> None:
    import pytest_socket

    from custom_components.appdock import backup as ha_backup

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    await manager.install(MOSQ, approved=[])
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "auth", {})  # always loaded in real HA
    await _setup(hass)
    ws = await hass_ws_client(hass)

    await ws.send_json({"id": 1, "type": "appdock/backup_create", "slug": MOSQ})
    name = (await ws.receive_json())["result"]["name"]
    await ws.send_json({"id": 2, "type": "appdock/backups"})
    assert [b["name"] for b in (await ws.receive_json())["result"]] == [name]

    # Signed download link, like the Apps page uses.
    await ws.send_json({"id": 3, "type": "auth/sign_path", "path": f"/api/appdock/backup/{name}"})
    signed = (await ws.receive_json())["result"]["path"]
    client = await hass_client()
    resp = await client.get(signed)
    assert resp.status == 200 and (await resp.read())[:2] == b"\x1f\x8b"

    # Restore after uninstalling: comes back, with its entry on the integration page.
    await hass.services.async_call(DOMAIN, "uninstall", {"slug": MOSQ}, blocking=True)
    await hass.async_block_till_done()
    await ws.send_json({"id": 4, "type": "appdock/backup_restore", "name": name})
    res = await ws.receive_json()
    assert res["success"], res
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert [s.data["slug"] for s in entry.subentries.values()] == [MOSQ]

    # Home Assistant's own backup: apps are written into the config folder, then removed.
    snap_dir = manager.settings.ha_config_dir / ".appdock" / "app_snapshots"
    await ha_backup.async_pre_backup(hass)
    assert len(list(snap_dir.glob("*.tar.gz"))) == 1
    await ha_backup.async_post_backup(hass)
    assert not list(snap_dir.glob("*.tar.gz"))


async def test_updates_through_home_assistant(hass: HomeAssistant, agent, hass_ws_client) -> None:
    import pytest_socket

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)

    async def no_fetch(urls, fetch=True):  # don't clone real repositories in tests
        return None

    manager.store.reload = no_fetch
    await manager.install(MOSQ, approved=[])
    await _setup(hass)
    ws = await hass_ws_client(hass)

    manager.store.apps[MOSQ].config = {**manager.store.apps[MOSQ].config, "version": "8.0.0"}
    await ws.send_json({"id": 1, "type": "appdock/check_updates"})
    assert (await ws.receive_json())["success"]
    await ws.send_json({"id": 2, "type": "appdock/list"})
    app = (await ws.receive_json())["result"]["apps"][0]
    assert app["version_latest"] == "8.0.0" and app["auto_update"] is False
    assert hass.states.get("update.mosquitto_broker_update").state == "on"

    # Turning auto update on installs the known update right away, without waiting
    # for the next update check.
    await ws.send_json({"id": 3, "type": "appdock/auto_update", "slug": MOSQ, "enabled": True})
    assert (await ws.receive_json())["success"]
    assert manager.state.apps[MOSQ]["auto_update"] is True
    for _ in range(100):
        if manager.state.apps[MOSQ]["version"] == "8.0.0" and not manager._background:
            break
        await asyncio.sleep(0.02)
    assert manager.state.apps[MOSQ]["version"] == "8.0.0"

    await ws.send_json({"id": 4, "type": "appdock/update_all"})
    assert (await ws.receive_json())["result"]["results"] == {}  # nothing left to update
    await hass.async_block_till_done()
    assert hass.states.get("update.mosquitto_broker_update").state == "off"


async def test_agent_switches_to_the_integration_version(hass: HomeAssistant, agent, caplog) -> None:
    from appdock_agent import __version__, self_update

    asked = []

    async def start(docker, version):
        asked.append(version)

    with patch("custom_components.appdock._integration_version", return_value="9.9.9"), \
            patch.object(self_update, "start", start), \
            patch("custom_components.appdock.AGENT_SWITCH_TIMEOUT", 0):  # don't wait for it
        entry = await _setup(hass)
        await hass.async_block_till_done()
    assert asked == ["9.9.9"]
    assert f"Switching the AppDock agent from {__version__} to 9.9.9" in caplog.text

    # An agent that can't switch (built from source, or older) just stays as it is.
    with patch("custom_components.appdock._integration_version", return_value="9.9.8"):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert "stays as it is, not 9.9.8" in caplog.text


async def test_same_version_asks_nothing(hass: HomeAssistant, agent) -> None:
    from appdock_agent import __version__, self_update

    asked = []

    async def start(docker, version):
        asked.append(version)

    with patch("custom_components.appdock._integration_version", return_value=__version__), \
            patch.object(self_update, "start", start):
        await _setup(hass)
        await hass.async_block_till_done()
    assert asked == []


async def test_outdated_agent_shows_repair_issue(hass: HomeAssistant, agent) -> None:
    from homeassistant.helpers import issue_registry as ir

    with patch("custom_components.appdock.const.MIN_AGENT_VERSION", "99.0.0"):
        await _setup(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "agent_outdated")
    assert issue and issue.translation_placeholders["required"] == "99.0.0"


async def test_settings_install_uninstall_dialog_commands(hass: HomeAssistant, agent, hass_ws_client) -> None:
    import pytest_socket

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    await _setup(hass)
    ws = await hass_ws_client(hass)

    async def call(i, **msg):
        await ws.send_json({"id": i, **msg})
        return await ws.receive_json()

    # Customize & install: validation errors come back before installing.
    bad = await call(1, type="appdock/validate", slug=MOSQ, options={"logins": [{"username": "x"}]})
    assert not bad["success"] and "password" in bad["error"]["message"]
    res = await call(2, type="appdock/install", slug=MOSQ, approve=[],
                     options={"logins": [{"username": "x", "password": "y"}], "require_certificate": False,
                              "certfile": "fullchain.pem"},
                     ports={"1883/tcp": 11883, "1884/tcp": None})
    assert res["success"], res
    await hass.async_block_till_done()
    assert manager.state.apps[MOSQ]["options"]["logins"] == [{"username": "x", "password": "y"}]
    assert manager.state.apps[MOSQ]["ports"]["1883/tcp"] == 11883

    # Settings dialog: load, then save options and ports.
    cur = (await call(3, type="appdock/app_settings", slug=MOSQ))["result"]
    assert cur["options"]["logins"][0]["username"] == "x" and cur["ports"]["1883/tcp"] == 11883
    assert "logins" in cur["schema"]
    res = await call(4, type="appdock/save_settings", slug=MOSQ,
                     options={**cur["options"], "certfile": "other.pem"}, ports={"1883/tcp": 1883, "1884/tcp": None})
    assert res["success"], res
    assert manager.state.apps[MOSQ]["options"]["certfile"] == "other.pem"
    assert manager.state.apps[MOSQ]["ports"]["1883/tcp"] == 1883
    res = await call(5, type="appdock/save_settings", slug=MOSQ, options={"require_certificate": "maybe"})
    assert not res["success"]

    # Uninstall from the Apps page also removes the entry on the integration page.
    res = await call(6, type="appdock/uninstall", slug=MOSQ, remove_data=True)
    assert res["success"], res
    await hass.async_block_till_done()
    assert MOSQ not in manager.state.apps
    assert not hass.config_entries.async_entries(DOMAIN)[0].subentries


async def test_app_options_like_ha(hass: HomeAssistant, agent, hass_ws_client) -> None:
    """Start on boot / Watchdog / Auto update / Show in sidebar, as on an app's Info tab."""
    import pytest_socket

    from appdock_agent.policy import requested_permissions

    manager, _, _ = agent
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    await manager.install(ZIG, approved=requested_permissions(manager.store.apps[ZIG].config))
    await _setup(hass)
    url = "app-" + ZIG.replace("_", "-")
    assert url in hass.data["frontend_panels"]
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "appdock/app_options", "slug": ZIG,
                        "boot": "manual", "watchdog": False, "ingress_panel": False})
    res = await ws.receive_json()
    assert res["success"], res
    assert url not in hass.data["frontend_panels"]  # "Show in sidebar" off
    await ws.send_json({"id": 2, "type": "appdock/list"})
    app = (await ws.receive_json())["result"]["apps"][0]
    assert (app["boot"], app["watchdog"], app["ingress_panel"], app["has_ingress"]) == ("manual", False, False, True)
    await ws.send_json({"id": 3, "type": "appdock/app_options", "slug": ZIG, "ingress_panel": True})
    assert (await ws.receive_json())["success"]
    assert url in hass.data["frontend_panels"]
    # Stopping from HA is the user's choice: the watchdog won't restart it.
    await ws.send_json({"id": 4, "type": "appdock/action", "slug": ZIG, "action": "stop"})
    assert (await ws.receive_json())["success"]
    assert manager.state.apps[ZIG]["user_stopped"] is True


def test_status_page_copies_are_identical():
    """The agent and the integration render the same page; keep the copies in sync."""
    from pathlib import Path
    root = Path(__file__).parent.parent
    assert (root / "agent/appdock_agent/status_page.py").read_text() == \
        (root / "custom_components/appdock/status_page.py").read_text()


async def test_blocked_install_says_only_why(hass: HomeAssistant, agent) -> None:
    """No "approve" hint: approving access can't help when new apps are turned off."""
    from homeassistant.exceptions import HomeAssistantError

    manager, _, _ = agent
    await _setup(hass)
    manager.settings.allow_install = False
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN, "install", {"slug": MOSQ}, blocking=True, return_response=True)
    assert str(err.value) == ("Installing new apps is turned off on this AppDock agent "
                              "(ALLOW_INSTALL=false). Installed apps can still be updated.")


async def test_install_password_from_home_assistant(hass: HomeAssistant, agent, hass_ws_client) -> None:
    """The page gets a code to ask for the password; only a proof reaches the agent."""
    from appdock_agent import install_password as ip

    manager, _, _ = agent
    await _setup(hass)
    with patch.object(ip, "ITERATIONS", 1000):
        manager.install_password = ip.InstallPassword("s3cret")
    sent: list[dict] = []
    original = manager.install

    async def spy(slug, **kwargs):
        sent.append(kwargs.get("password"))
        return await original(slug, **kwargs)

    manager.install = spy
    ws = await hass_ws_client(hass)

    async def install(msg_id: int, **extra) -> dict:
        await ws.send_json({"id": msg_id, "type": "appdock/install", "slug": MOSQ, **extra})
        return await ws.receive_json()

    with patch.object(ip, "ITERATIONS", 1000):
        assert (await install(1))["error"]["code"] == "password_required"
        assert (await install(2, password="nope"))["error"]["code"] == "password_wrong"
        result = await install(3, password="s3cret")
    assert result["success"], result
    assert MOSQ in manager.state.apps
    assert "s3cret" not in str(sent) and sent[-1]["proof"]  # never the password itself
