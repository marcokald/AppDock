"""Emulation of the Supervisor API endpoints that apps call through `bashio`.

Reachable only on the app network as http://supervisor. Every request must carry the
calling app's own token, so an app can only see and change its own data.
"""

from __future__ import annotations

import asyncio
import logging
import uuid as uuidlib
from typing import Any

import aiohttp
from aiohttp import web

from . import __version__
from .manager import Manager
from .options import OptionsError, validate

_LOGGER = logging.getLogger(__name__)
APP_KEY = web.AppKey("manager", Manager)

_HOP_HEADERS = {
    "host", "authorization", "x-supervisor-token", "x-hassio-key", "content-length",
    "transfer-encoding", "connection", "keep-alive",
}


def ok(data: Any = None) -> web.Response:
    return web.json_response({"result": "ok", "data": data if data is not None else {}})


def error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"result": "error", "message": message}, status=status)


def _token(request: web.Request) -> str | None:
    token = request.headers.get("X-Supervisor-Token") or request.headers.get("X-Hassio-Key")
    if token:
        return token
    auth = request.headers.get("Authorization", "")
    return auth[7:] if auth.lower().startswith("bearer ") else None


@web.middleware
async def auth_middleware(request: web.Request, handler):
    # The websocket proxy authenticates inside the websocket handshake instead.
    if request.path in ("/core/websocket", "/homeassistant/websocket"):
        return await handler(request)
    manager = request.app[APP_KEY]
    token = _token(request)
    slug = manager.state.app_by_token(token) if token else None
    if not slug:
        return error("Unauthorized", 401)
    request["slug"] = slug
    return await handler(request)


def _cfg(request: web.Request) -> dict[str, Any]:
    return request.app[APP_KEY].installed_definition(request["slug"]).config


def _service_rules(cfg: dict[str, Any]) -> dict[str, set[str]]:
    rules: dict[str, set[str]] = {}
    for entry in cfg.get("services", []) or []:
        name, _, mode = entry.partition(":")
        rules.setdefault(name, set()).add(mode)
    return rules


# --- general ---------------------------------------------------------------------
async def ping(request: web.Request) -> web.Response:
    return ok()


async def supervisor_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    return ok({
        "version": f"appdock-{__version__}", "version_latest": f"appdock-{__version__}",
        "channel": "stable", "arch": m.settings.arch, "supported": False, "healthy": True,
        "timezone": m.settings.timezone, "logging": "info", "debug": False,
        "addons": [{"slug": s, "version": r["version"]} for s, r in m.state.apps.items()],
    })


async def root_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    ha_version = await m.ha.core_version() if m.ha.configured else None
    return ok({
        "supervisor": f"appdock-{__version__}", "homeassistant": ha_version,
        "hassos": None, "docker": None, "hostname": "appdock",
        "operating_system": "Docker", "machine": m.settings.arch, "arch": m.settings.arch,
        "supported_arch": [m.settings.arch], "supported": False, "channel": "stable",
        "logging": "info", "state": "running", "timezone": m.settings.timezone,
    })


async def core_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    version = await m.ha.core_version() if m.ha.configured else None
    url = m.ha.url or ""
    port = int(url.rsplit(":", 1)[1].split("/")[0]) if url.count(":") == 2 else 8123
    return ok({"version": version, "version_latest": version, "update_available": False,
               "machine": m.settings.arch, "ip_address": m.state.data["ha"].get("host_ip"),
               "arch": m.settings.arch, "ssl": url.startswith("https"), "port": port,
               "watchdog": False, "boot": True, "audio_input": None, "audio_output": None})


async def host_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    return ok({"hostname": "appdock", "operating_system": "Docker",
               "chassis": None, "features": [], "timezone": m.settings.timezone})


async def os_info(request: web.Request) -> web.Response:
    return ok({"version": None, "version_latest": None, "board": None, "boot": None})


def _interfaces(m) -> list[dict]:
    """The computer's network interfaces, as reported by HA (which runs on the host
    network). Apps on the host network, like AdGuard, bind to these addresses."""
    ha = m.state.data["ha"]
    adapters = ha.get("adapters") or []
    if not adapters and ha.get("host_ip"):
        adapters = [{"name": "eth0", "default": True, "enabled": True,
                     "ipv4": [{"address": ha["host_ip"], "network_prefix": 24}], "ipv6": []}]
    interfaces = []
    for a in adapters:
        if not a.get("enabled", True) and not a.get("default"):
            continue
        name = a["name"]
        kind = "wireless" if name.startswith(("wl", "wlan")) else "ethernet"
        interfaces.append({
            "interface": name, "type": kind, "enabled": True, "connected": True,
            "primary": bool(a.get("default")), "mac": None,
            "ipv4": {"method": "auto", "nameservers": [], "gateway": None, "ready": True,
                     "address": [f"{i['address']}/{i.get('network_prefix', 24)}" for i in a.get("ipv4", [])]},
            "ipv6": {"method": "auto", "nameservers": [], "gateway": None,
                     "ready": bool(a.get("ipv6")),
                     "address": [f"{i['address']}/{i.get('network_prefix', 64)}" for i in a.get("ipv6", [])]},
            "wifi": None, "vlan": None,
        })
    if interfaces and not any(i["primary"] for i in interfaces):
        interfaces[0]["primary"] = True
    return interfaces


async def network_interface_info(request: web.Request) -> web.Response:
    """/network/interface/<name>/info; bashio uses "default" (the primary interface)."""
    m = request.app[APP_KEY]
    name = request.match_info["interface"]
    for iface in _interfaces(m):
        if iface["interface"] == name or (name == "default" and iface["primary"]):
            return ok(iface)
    return error(f"Interface {name} not found", 404)


async def network_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    interfaces = _interfaces(m)
    return ok({"interfaces": interfaces,
               "docker": {"interface": "hassio", "address": "172.30.32.0/23",
                          "gateway": "172.30.32.1", "dns": "172.30.32.3"},
               "host_internet": True, "supervisor_internet": True})


# --- other apps and plugin info -----------------------------------------------------
def _role(request: web.Request) -> str:
    """The app's Supervisor API role; manager/admin only when the user approved it."""
    m = request.app[APP_KEY]
    cfg = _cfg(request)
    role = cfg.get("hassio_role", "default") if cfg.get("hassio_api") else "default"
    if role in ("manager", "admin") and f"hassio_role:{role}" not in m.record(request["slug"])["granted"]:
        return "default"
    return role


def _require_manager(request: web.Request) -> web.Response | None:
    if _role(request) not in ("manager", "admin"):
        return error("This app isn't allowed to manage other apps", 403)
    return None


async def _app_summary(m, slug: str) -> dict:
    info = await m.info(slug)
    return {
        "name": info["name"], "slug": slug, "description": info["description"],
        "version": info["version"], "version_latest": info["version_latest"],
        "update_available": info["version"] != info["version_latest"],
        "state": info["state"], "repository": m.installed_definition(slug).repo_id,
        "icon": False, "logo": False, "url": info.get("url"),
    }


async def apps_list(request: web.Request) -> web.Response:
    if denied := _require_manager(request):
        return denied
    m = request.app[APP_KEY]
    # A copy: an install or uninstall can change the apps while we await their info.
    apps = [await _app_summary(m, slug) for slug in list(m.state.apps) if slug in m.state.apps]
    return ok({"addons": apps, "apps": apps})


async def other_app_info(request: web.Request) -> web.Response:
    """/addons/<slug>/info for another app (the Supervisor allows this for every role)."""
    m = request.app[APP_KEY]
    slug = request.match_info["slug"]
    if slug not in m.state.apps:
        return error(f"App {slug} is not installed", 404)
    return ok(await _app_summary(m, slug))


async def other_app_action(request: web.Request) -> web.Response:
    if denied := _require_manager(request):
        return denied
    m = request.app[APP_KEY]
    slug, action = request.match_info["slug"], request.match_info["action"]
    if slug not in m.state.apps:
        return error(f"App {slug} is not installed", 404)
    await getattr(m, {"start": "user_start", "stop": "user_stop"}.get(action, action))(slug)
    return ok()


async def store_info(request: web.Request) -> web.Response:
    if denied := _require_manager(request):
        return denied
    m = request.app[APP_KEY]
    apps = []
    for a in m.store.apps.values():
        installed = m.state.apps.get(a.full_slug)
        apps.append({
            "name": a.config.get("name"), "slug": a.full_slug,
            "description": a.config.get("description", ""), "repository": a.repo_id,
            "version": installed["version"] if installed else None,
            "version_latest": a.version, "installed": bool(installed),
            "update_available": bool(installed) and installed["version"] != a.version,
            "available": a.unsupported_reason(m.settings.arch) is None,
            "advanced": False, "stage": a.config.get("stage", "stable"),
            "url": a.config.get("url"), "icon": False, "logo": False, "build": a.needs_build,
        })
    return ok({"addons": apps, "apps": apps,
               "repositories": [{"slug": u, "source": u} for u in m.state.repositories]})


async def plugin_info(request: web.Request) -> web.Response:
    """audio/dns/multicast/cli/observer: there are no Supervisor plugins here."""
    return ok({"version": None, "version_latest": None, "update_available": False})


async def resolution_info(request: web.Request) -> web.Response:
    return ok({"unsupported": [], "unhealthy": [], "suggestions": [], "issues": [], "checks": []})


async def hardware_info(request: web.Request) -> web.Response:
    return ok({"devices": [], "drives": []})


async def available_updates(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    updates = []
    for slug, rec in m.state.apps.items():
        latest = m.store.apps.get(slug)
        if latest and latest.version != rec["version"]:
            updates.append({"type": "addon", "name": latest.config.get("name"),
                            "version_latest": latest.version, "panel_path": f"/app-{slug}"})
    return ok({"available_updates": updates})


# --- the calling app ------------------------------------------------------------
async def self_info(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    info = await m.info(request["slug"])
    cfg = _cfg(request)
    ingress = info.pop("ingress")
    info.update({
        "arch": cfg.get("arch", []), "update_available": info["version"] != info["version_latest"],
        "repository": m.installed_definition(request["slug"]).repo_id,
        "network": info.pop("ports"), "host_network": bool(cfg.get("host_network")),
        "ingress": bool(ingress),
        "ingress_url": ingress["url"] if ingress else None,
        "ingress_entry": ingress["entry"] if ingress else None,
        "ingress_port": ingress["port"] if ingress else None,
        "ingress_panel": bool(ingress) and info.get("ingress_panel", True),
        "ip_address": await m.app_ip(request["slug"]), "boot": info.get("boot", "auto"),
        "auto_update": False, "protected": True, "rating": 0,
        "homeassistant_api": bool(cfg.get("homeassistant_api")),
        "hassio_api": bool(cfg.get("hassio_api")), "auth_api": bool(cfg.get("auth_api")),
        "translations": {}, "watchdog": info.get("watchdog", True), "devices": cfg.get("devices", []),
    })
    return ok(info)


async def self_options_config(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    return ok(m.record(request["slug"])["options"])


async def self_options(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    body = await request.json()
    if "options" not in body:
        return ok()  # other fields (boot, watchdog, network) are managed by the user
    try:
        await m.set_options(request["slug"], body["options"], restart=False)
    except OptionsError as err:
        return error(str(err))
    return ok()


async def self_options_validate(request: web.Request) -> web.Response:
    cfg = _cfg(request)
    m = request.app[APP_KEY]
    try:
        validate(cfg.get("schema"), m.record(request["slug"])["options"])
    except OptionsError as err:
        return ok({"message": str(err), "valid": False, "pwned": False})
    return ok({"message": "", "valid": True, "pwned": False})


async def self_stats(request: web.Request) -> web.Response:
    return ok({"cpu_percent": 0, "memory_usage": 0, "memory_limit": 0, "memory_percent": 0,
               "network_rx": 0, "network_tx": 0, "blk_read": 0, "blk_write": 0})


async def self_restart(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    # Restarting stops this very request's caller; reply first, restart after.
    asyncio.get_running_loop().call_later(0.5, lambda: asyncio.ensure_future(m.restart(request["slug"])))
    return ok()


# --- services & discovery -----------------------------------------------------
async def services_list(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    return ok({"services": [
        {"slug": name, "available": True, "providers": [s["provider"]]}
        for name, s in m.state.services.items()
    ]})


async def service_get(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    name = request.match_info["service"]
    if not _service_rules(_cfg(request)).get(name, set()) & {"need", "want", "provide"}:
        return error(f"App has no access to service {name}", 403)
    svc = m.state.services.get(name)
    return ok(svc["config"] if svc else {})


async def service_set(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    name = request.match_info["service"]
    if "provide" not in _service_rules(_cfg(request)).get(name, set()):
        return error(f"App can't provide service {name}", 403)
    m.state.services[name] = {"provider": request["slug"], "config": await request.json()}
    m.state.save()
    return ok()


async def service_delete(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    name = request.match_info["service"]
    svc = m.state.services.get(name)
    if svc and svc["provider"] == request["slug"]:
        m.state.services.pop(name)
        m.state.save()
    return ok()


async def discovery_add(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    body = await request.json()
    service = body.get("service")
    if service not in (_cfg(request).get("discovery") or []):
        return error(f"App may not announce discovery for {service}", 403)
    # Replace an earlier message from the same app for the same service.
    for u, d in list(m.state.discovery.items()):
        if d["addon"] == request["slug"] and d["service"] == service:
            m.state.discovery.pop(u)
    uid = uuidlib.uuid4().hex
    m.state.discovery[uid] = {"uuid": uid, "addon": request["slug"], "service": service,
                              "config": body.get("config", {})}
    m.state.save()
    return ok({"uuid": uid})


async def discovery_delete(request: web.Request) -> web.Response:
    m = request.app[APP_KEY]
    uid = request.match_info["uuid"]
    d = m.state.discovery.get(uid)
    if d and d["addon"] == request["slug"]:
        m.state.discovery.pop(uid)
        m.state.save()
    return ok()


# --- auth (validate HA user credentials) ------------------------------------
async def auth(request: web.Request) -> web.Response:
    if not _cfg(request).get("auth_api"):
        return error("App has no access to the auth API", 403)
    m = request.app[APP_KEY]
    if request.content_type == "application/json":
        body = await request.json()
    else:
        body = dict(await request.post())
    username, password = body.get("username"), body.get("password")
    if not username or not password:
        return error("Username and password required", 401)
    if await m.ha.validate_login(str(username), str(password)):
        return ok()
    return error("Invalid credentials", 401)


# --- Home Assistant API proxy -----------------------------------------------
async def core_api_proxy(request: web.Request) -> web.StreamResponse:
    if not _cfg(request).get("homeassistant_api"):
        return error("App has no access to the Home Assistant API", 403)
    m = request.app[APP_KEY]
    path = "/api/" + request.match_info.get("tail", "")
    upstream = await m.ha.request(
        request.method, path, params=request.query, data=await request.read(),
        content_type=request.headers.get("Content-Type"),
    )
    async with upstream:
        headers = {k: v for k, v in upstream.headers.items() if k.lower() not in _HOP_HEADERS}
        return web.Response(status=upstream.status, body=await upstream.read(), headers=headers)


async def core_websocket_proxy(request: web.Request) -> web.WebSocketResponse:
    m = request.app[APP_KEY]
    client = web.WebSocketResponse(heartbeat=30)
    await client.prepare(request)
    session: aiohttp.ClientSession = m.ha.session
    try:
        async with session.ws_connect(m.ha.websocket_url, heartbeat=30) as upstream:
            await client.send_json(await upstream.receive_json())  # auth_required
            hello = await client.receive_json(timeout=10)
            token = hello.get("access_token") or hello.get("api_password") or ""
            slug = m.state.app_by_token(token)
            if hello.get("type") != "auth" or not slug or not (
                m.installed_definition(slug).config.get("homeassistant_api")
            ):
                await client.send_json({"type": "auth_invalid", "message": "Invalid access"})
                return client
            await upstream.send_json({"type": "auth", "access_token": await m.ha.access_token()})

            async def pump(src, dst):
                async for msg in src:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        await dst.send_str(msg.data)
                    elif msg.type == aiohttp.WSMsgType.BINARY:
                        await dst.send_bytes(msg.data)
                    else:
                        break

            tasks = [asyncio.ensure_future(pump(client, upstream)),
                     asyncio.ensure_future(pump(upstream, client))]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _LOGGER.warning("Websocket proxy closed: %s", err)
    finally:
        await client.close()
    return client


async def not_supported(request: web.Request) -> web.Response:
    _LOGGER.info("App %s called unsupported endpoint %s %s",
                 request.get("slug"), request.method, request.path)
    return error(f"{request.path} is not supported by appdock", 501)


def create_app(manager: Manager) -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    app[APP_KEY] = manager
    r = app.router
    r.add_get("/supervisor/ping", ping)
    r.add_get("/supervisor/info", supervisor_info)
    r.add_get("/info", root_info)
    r.add_get("/core/info", core_info)
    r.add_get("/homeassistant/info", core_info)
    r.add_get("/host/info", host_info)
    r.add_get("/os/info", os_info)
    r.add_get("/network/info", network_info)
    # The Supervisor serves both the new /apps and the legacy /addons paths.
    for base in ("/apps/self", "/addons/self"):
        r.add_get(f"{base}/info", self_info)
        r.add_get(f"{base}/options/config", self_options_config)
        r.add_post(f"{base}/options", self_options)
        r.add_post(f"{base}/options/validate", self_options_validate)
        r.add_get(f"{base}/stats", self_stats)
        r.add_post(f"{base}/restart", self_restart)
    for prefix in ("/addons", "/apps"):
        r.add_get(prefix, apps_list)
        r.add_get(prefix + "/{slug}/info", other_app_info)
        r.add_post(prefix + "/{slug}/{action:start|stop|restart}", other_app_action)
    r.add_get("/store", store_info)
    r.add_get("/store/addons", store_info)
    r.add_get("/store/apps", store_info)
    r.add_get("/network/interface/{interface}/info", network_interface_info)
    for plugin in ("audio", "dns", "multicast", "cli", "observer"):
        r.add_get(f"/{plugin}/info", plugin_info)
    r.add_get("/resolution/info", resolution_info)
    r.add_get("/hardware/info", hardware_info)
    r.add_get("/available_updates", available_updates)
    r.add_get("/services", services_list)
    r.add_get("/services/{service}", service_get)
    r.add_post("/services/{service}", service_set)
    r.add_delete("/services/{service}", service_delete)
    r.add_post("/discovery", discovery_add)
    r.add_delete("/discovery/{uuid}", discovery_delete)
    r.add_post("/auth", auth)
    for prefix in ("/core", "/homeassistant"):
        r.add_get(f"{prefix}/websocket", core_websocket_proxy)
        r.add_route("*", prefix + "/api/{tail:.*}", core_api_proxy)
    r.add_route("*", "/{tail:.*}", not_supported)
    return app
