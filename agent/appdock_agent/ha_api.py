"""The API Home Assistant uses to control the agent. Served only on a Unix socket."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from . import __version__, self_update, status_page
from .backups import Backups
from .container import container_name
from .manager import AppError, Manager
from .options import OptionsError, validate
from .install_password import InstallPasswordError
from .policy import NewAppsBlocked, PolicyError
from .proxy import forward_headers, is_websocket, proxy_http, proxy_websocket

_LOGGER = logging.getLogger(__name__)
# Set by the integration: "1" when the HA user opening an app's UI is an admin.
ADMIN_HEADER = "X-AppDock-Admin"
# On the status page shown while an app's UI can't be reached.
STATUS_HEADER = "X-AppDock-Status"
APP_KEY = web.AppKey("manager", Manager)
PAIRING_KEY = web.AppKey("pairing", dict)
INGRESS_SESSION_KEY = web.AppKey("ingress_session", aiohttp.ClientSession)
BACKUPS_KEY = web.AppKey("backups", Backups)
MAX_PAIRING_ATTEMPTS = 5


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_pairing_code(app: web.Application) -> None:
    """Create a new single-use code and log it.

    While AppDock isn't paired, the code is also written next to each socket (a 0700
    folder in HA's config folder that apps never see), so the integration can pair
    without the user copying anything. Once paired, that file is removed: pairing
    again (taking over the agent) then needs the code from the agent's log, which
    only someone with access to the computer can read. Codes change on every agent
    start and after each use.
    """
    pairing = app[PAIRING_KEY]
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    pairing.update(code=code, failures=0)
    _LOGGER.warning("Pairing code for Home Assistant: %s", code)
    write_pairing_files(app)


def write_pairing_files(app: web.Application) -> None:
    """Keep the pairing code file only while AppDock isn't paired."""
    pairing = app[PAIRING_KEY]
    paired = bool(app[APP_KEY].state.data.get("api_token_hash"))
    for path in pairing.get("files", []):
        if paired:
            path.unlink(missing_ok=True)
            continue
        if not path.parent.is_dir():
            continue
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(pairing["code"] + "\n")
        os.replace(tmp, path)


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if request.path in ("/v1/health", "/v1/pair"):
        return await handler(request)
    expected = request.app[APP_KEY].state.data.get("api_token_hash")
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not expected or not token or not hmac.compare_digest(_hash(token), expected):
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


@web.middleware
async def error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except InstallPasswordError as err:
        return web.json_response({"error": err.code, "message": str(err)}, status=403)
    except NewAppsBlocked as err:
        return web.json_response({"error": "new_apps_blocked", "message": str(err)}, status=403)
    except PolicyError as err:
        return web.json_response({"error": "permission_required", "message": str(err)}, status=403)
    except (AppError, OptionsError, ValueError) as err:
        return web.json_response({"error": "bad_request", "message": str(err)}, status=400)
    except web.HTTPException:
        raise
    except Exception as err:  # noqa: BLE001
        _LOGGER.exception("Request %s failed", request.path)
        return web.json_response({"error": "internal", "message": str(err)}, status=500)


def _m(request: web.Request) -> Manager:
    return request.app[APP_KEY]


async def _body(request: web.Request) -> dict[str, Any]:
    if not request.can_read_body:
        return {}
    data = await request.json()
    if not isinstance(data, dict):
        raise ValueError("JSON object expected")
    return data


async def health(request: web.Request) -> web.Response:
    paired = bool(_m(request).state.data.get("api_token_hash"))
    return web.json_response({"ok": True, "version": __version__, "paired": paired})


async def pair(request: web.Request) -> web.Response:
    m = _m(request)
    pairing = request.app[PAIRING_KEY]
    body = await _body(request)
    code = str(body.get("code", "")).strip().upper()
    if not hmac.compare_digest(code.encode(), pairing["code"].encode()):
        pairing["failures"] += 1
        if pairing["failures"] >= MAX_PAIRING_ATTEMPTS:
            new_pairing_code(request.app)
        return web.json_response({"error": "invalid_code"}, status=403)

    # Find a URL where the agent can actually reach HA, before committing anything.
    refresh_token = body.get("refresh_token")
    urls = [u for u in [body.get("ha_url"), *body.get("ha_urls", [])] if u]
    if urls and not body.get("ha_url"):  # a URL typed by the user is used as is
        # HA runs on the host network: the app network's gateway is the host as well.
        gateway = await m.backend.network_gateway(m.settings.app_network)
        if gateway:
            parsed = urlsplit(urls[0])
            urls.append(f"{parsed.scheme}://{gateway}:{parsed.port or 8123}")
    ha_url = None
    for url in dict.fromkeys(urls):
        if await m.ha.probe(url, refresh_token):
            ha_url = url
            break
    if not ha_url:
        # The code stays valid, so the user can retry with another URL.
        return web.json_response({
            "error": "ha_unreachable",
            "message": "The agent could not reach Home Assistant at: " + ", ".join(urls),
        }, status=400)

    token = secrets.token_urlsafe(32)
    m.state.data["api_token_hash"] = _hash(token)
    m.state.data["ha"] = {"url": ha_url, "refresh_token": refresh_token,
                          "host_ip": body.get("host_ip")}
    m.state.save()
    m.ha.configure(ha_url, refresh_token)
    new_pairing_code(request.app)  # a code is single use
    _LOGGER.info("Paired with Home Assistant at %s", ha_url)
    return web.json_response({"token": token, "version": __version__,
                              "arch": m.settings.arch, "ha_url": ha_url})


async def unpair(request: web.Request) -> web.Response:
    """HA's integration is being removed: forget it, so a new setup can pair by itself."""
    m = _m(request)
    m.state.data.pop("api_token_hash", None)
    m.state.save()
    new_pairing_code(request.app)
    _LOGGER.info("Unpaired from Home Assistant")
    return web.json_response({"ok": True})


async def host(request: web.Request) -> web.Response:
    """HA tells the agent the computer's LAN address (apps ask for it) and time zone."""
    m = _m(request)
    body = await _body(request)
    if body.get("time_zone"):
        m.state.data["ha"]["time_zone"] = str(body["time_zone"])
        if "TZ" not in os.environ:  # TZ set on the agent wins
            m.settings.timezone = str(body["time_zone"])
    if body.get("host_ip"):
        m.state.data["ha"]["host_ip"] = str(body["host_ip"])
    if isinstance(body.get("adapters"), list):
        m.state.data["ha"]["adapters"] = body["adapters"]
    m.state.save()
    return web.json_response({"ok": True})


async def info(request: web.Request) -> web.Response:
    import shutil

    m = _m(request)
    usage = shutil.disk_usage(m.settings.data_dir)
    return web.json_response({
        "disk_free_mb": usage.free // (1024 * 1024),
        "version": __version__, "arch": m.settings.arch,
        "repositories": m.state.repositories, "apps_installed": len(m.state.apps),
        "store_size": len(m.store.apps), "ha_connected": m.ha.configured,
        "self_update": await self_update.status(getattr(m.backend, "docker", None)),
    })


async def agent_update(request: web.Request) -> web.Response:
    """Switch the agent to another version of its published image (HA's version)."""
    version = str((await _body(request)).get("version", "")).strip()
    if not version or version == __version__:
        return web.json_response({"started": False, "version": __version__})
    try:
        await self_update.start(getattr(_m(request).backend, "docker", None), version)
    except self_update.SelfUpdateError as err:
        return web.json_response({"error": "self_update", "message": str(err)}, status=400)
    return web.json_response({"started": True, "version": version})


async def repositories(request: web.Request) -> web.Response:
    return web.json_response(_m(request).state.repositories)


async def repository_add(request: web.Request) -> web.Response:
    m = _m(request)
    url = str((await _body(request)).get("url", "")).strip().rstrip("/")
    if not url.startswith("https://"):
        raise ValueError("Repository URL must start with https://")
    allowed = m.settings.allowed_repositories
    if allowed and not any(url.startswith(p) for p in allowed):
        raise PolicyError("This repository is not on the agent's ALLOWED_REPOSITORIES list")
    if url not in m.state.repositories:
        await m.store.sync_repository(url)
        m.state.repositories.append(url)
        m.state.save()
        await m.store.reload(m.state.repositories, fetch=False)
    return web.json_response(m.state.repositories)


async def repository_remove(request: web.Request) -> web.Response:
    m = _m(request)
    url = str((await _body(request)).get("url", "")).strip().rstrip("/")
    if url in m.state.repositories:
        m.state.repositories.remove(url)
        m.state.save()
        await m.store.reload(m.state.repositories, fetch=False)
    return web.json_response(m.state.repositories)


async def store_reload(request: web.Request) -> web.Response:
    m = _m(request)
    await m.store.reload(m.state.repositories, fetch=True)
    m.auto_update_soon()  # "Check for updates" also installs the automatic ones
    return web.json_response({"apps": len(m.store.apps)})


async def store_list(request: web.Request) -> web.Response:
    m = _m(request)
    items = []
    for app in sorted(m.store.apps.values(), key=lambda a: a.config.get("name", a.slug).lower()):
        s = app.summary(m.settings.arch)
        s["installed"] = app.full_slug in m.state.apps
        s["warnings"] = m.warnings(app.config, app.config.get("options"))
        s["download_size"] = m.download_size(app)
        items.append(s)
    return web.json_response(items)


async def store_app(request: web.Request) -> web.Response:
    m = _m(request)
    app = m.definition(request.match_info["slug"])
    s = app.summary(m.settings.arch)
    s.update(options=app.config.get("options"), schema=app.config.get("schema"),
             ports=app.config.get("ports"), readme=app.readme,
             installed=app.full_slug in m.state.apps,
             warnings=m.warnings(app.config, app.config.get("options")),
             # Field names/descriptions shipped by the app (translations/en.yaml).
             translations=app.translations)
    return web.json_response(s)


async def store_icon(request: web.Request) -> web.StreamResponse:
    app = _m(request).definition(request.match_info["slug"])
    icon = app.icon_path() if app.path.is_dir() else None
    if not icon:
        raise web.HTTPNotFound()
    return web.FileResponse(icon, headers={"Cache-Control": "max-age=86400"})


async def store_app_validate(request: web.Request) -> web.Response:
    """Validate options for an app before installing it (used by the install wizard)."""
    m = _m(request)
    app = m.definition(request.match_info["slug"])
    body = await _body(request)
    merged = {**(app.config.get("options") or {}), **(body.get("options") or {})}
    return web.json_response({"options": validate(app.config.get("schema"), merged)})


async def apps_list(request: web.Request) -> web.Response:
    m = _m(request)
    # A copy: an install or uninstall can change the apps while we await their info.
    return web.json_response([await m.info(slug) for slug in list(m.state.apps)
                              if slug in m.state.apps])


async def app_info(request: web.Request) -> web.Response:
    return web.json_response(await _m(request).info(request.match_info["slug"]))


async def app_install(request: web.Request) -> web.Response:
    body = await _body(request)
    result = await _m(request).install(
        request.match_info["slug"],
        approved=list(body.get("approve", [])),
        options=body.get("options"),
        ports=body.get("ports"),
        devices=body.get("devices"),
        start=bool(body.get("start", True)),
        version=body.get("version") or None,
        password=body.get("password") or None,
    )
    return web.json_response(result)


async def store_app_versions(request: web.Request) -> web.Response:
    """Versions that can be installed here, newest first; the first is the repository's."""
    return web.json_response(
        {"versions": await _m(request).available_versions(request.match_info["slug"])})


async def app_progress(request: web.Request) -> web.Response:
    """Progress of a running install or update of the app, or null."""
    return web.json_response(_m(request).progress.get(request.match_info["slug"]))


async def app_cancel(request: web.Request) -> web.Response:
    """Cancel a running install (while it's downloading or building)."""
    await _m(request).cancel_install(request.match_info["slug"])
    return web.json_response({"ok": True})


async def app_update(request: web.Request) -> web.Response:
    return web.json_response(await _m(request).update(request.match_info["slug"]))


async def app_uninstall(request: web.Request) -> web.Response:
    body = await _body(request)
    await _m(request).uninstall(request.match_info["slug"], bool(body.get("remove_data", False)))
    return web.json_response({"ok": True})


async def app_options(request: web.Request) -> web.Response:
    body = await _body(request)
    return web.json_response(
        await _m(request).set_options(request.match_info["slug"], body.get("options", {}))
    )


def _action(name: str):
    # Start/stop from HA are the user's choice: the watchdog respects them.
    method = {"start": "user_start", "stop": "user_stop"}.get(name, name)

    async def handler(request: web.Request) -> web.Response:
        await getattr(_m(request), method)(request.match_info["slug"])
        return web.json_response({"ok": True})
    return handler


async def app_settings(request: web.Request) -> web.Response:
    body = await _body(request)
    allowed = {k: body[k] for k in ("boot", "watchdog", "auto_update", "ingress_panel") if k in body}
    return web.json_response(_m(request).set_app_options(request.match_info["slug"], **allowed))


async def app_ports(request: web.Request) -> web.Response:
    body = await _body(request)
    return web.json_response(
        await _m(request).set_ports(request.match_info["slug"], body.get("ports") or {}))


async def app_auto_update(request: web.Request) -> web.Response:
    body = await _body(request)
    _m(request).set_auto_update(request.match_info["slug"], bool(body.get("enabled")))
    return web.json_response({"ok": True})


async def app_logs(request: web.Request) -> web.Response:
    tail = int(request.query.get("tail", "200"))
    return web.Response(text=await _m(request).logs(request.match_info["slug"], tail))


def _app_host(app, slug: str, host: str | None) -> bool:
    """True if `host` is the app's own address on the app network."""
    return host in (app.hostname, slug, "localhost", "127.0.0.1", None) or str(
        host or "").startswith("172.30.")


async def rewrite_for_ha(m: Manager, slug: str, config: dict[str, Any]) -> dict[str, Any]:
    """Point discovery info at an address HA can reach (see Settings.ha_app_host).

    Handles both {"host": ..., "port": ...} (MQTT) and {"uri": "tcp://host:port"}
    (Wyoming: Piper, Whisper, openWakeWord).
    """
    from urllib.parse import urlsplit, urlunsplit

    from .container import container_name

    host_for_ha = m.settings.ha_app_host
    if not host_for_ha or slug not in m.state.apps:
        return config
    app = m.installed_definition(slug)

    uri = urlsplit(config["uri"]) if isinstance(config.get("uri"), str) else None
    host = uri.hostname if uri else config.get("host")
    port = uri.port if uri else config.get("port")
    if not port or not _app_host(app, slug, host):
        return config
    if app.config.get("host_network"):
        published = port
    else:
        ports = await m.backend.published_ports(container_name(app))
        published = ports.get(f"{port}/tcp")
    if not published:
        _LOGGER.warning("%s announced port %s but it isn't published on the host; "
                        "HA won't be able to reach it", slug, port)
        return config
    if uri:
        netloc = f"{host_for_ha}:{published}"
        return {**config, "uri": urlunsplit((uri.scheme, netloc, uri.path, uri.query, uri.fragment))}
    return {**config, "host": host_for_ha, "port": int(published)}


async def discovery(request: web.Request) -> web.Response:
    m = _m(request)
    items = []
    for d in list(m.state.discovery.values()):  # a copy: it can change while we await
        name = m.installed_definition(d["addon"]).config.get("name", d["addon"]) \
            if d["addon"] in m.state.apps else d["addon"]
        items.append({**d, "addon_name": name,
                      "config": await rewrite_for_ha(m, d["addon"], d["config"])})
    return web.json_response(items)


async def ingress(request: web.Request) -> web.StreamResponse:
    """Forward a request for an app's UI. HA has already checked the user's session.

    The request leaves the agent from its address on the app network (172.30.32.2 in
    the default setup), which is where apps expect ingress traffic from on HAOS.
    """
    m = _m(request)
    slug = m.slug_by_ingress_token(request.match_info["token"])
    if not slug:
        raise web.HTTPNotFound()
    url = f"{m.ingress_target(slug)}/{request.match_info['path']}"
    headers = forward_headers(request.headers, drop=("authorization", ADMIN_HEADER))
    session = request.app[INGRESS_SESSION_KEY]
    try:
        if is_websocket(request):
            return await proxy_websocket(request, session, url, headers)
        return await proxy_http(request, session, url, headers)
    except aiohttp.ClientConnectorError as err:
        _LOGGER.debug("UI of %s not reachable: %s", slug, err)
        if is_websocket(request):
            raise web.HTTPBadGateway(text="The app's web interface isn't reachable.") from err
        return await ingress_status_page(request, m, slug)


async def ingress_status_page(request: web.Request, m: Manager, slug: str) -> web.Response:
    """A friendly page saying why the app can't be reached (starting, stopped, ...)."""
    kind = await m.ui_status(slug)
    admin = request.headers.get(ADMIN_HEADER) == "1"
    app = m.installed_definition(slug)
    cfg = app.config
    has_icon = (m.store.apps.get(slug) or app).icon_path() is not None
    log = ""
    if admin and kind in ("crashed", "not_responding", "restarting"):
        try:
            log = await m.backend.logs(container_name(app), tail=40)
        except Exception:  # noqa: BLE001 - the page works without it
            log = ""
    page = status_page.render(kind, name=cfg.get("name", slug), slug=slug,
                              has_icon=has_icon, log=log, admin=admin)
    return web.Response(status=503, text=page, content_type="text/html", headers={
        STATUS_HEADER: kind, "Retry-After": "3", "Cache-Control": "no-store"})


# --- backups -------------------------------------------------------------------------
async def backups_list(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[BACKUPS_KEY].list))


async def backup_create(request: web.Request) -> web.Response:
    return web.json_response(await request.app[BACKUPS_KEY].create(request.match_info["slug"]))


async def backup_restore(request: web.Request) -> web.Response:
    body = await _body(request)
    return web.json_response(await request.app[BACKUPS_KEY].restore(
        request.match_info["name"], list(body.get("approve", [])),
        password=body.get("password") or None))


async def install_challenge(request: web.Request) -> web.Response:
    """A single-use challenge for the install password (required: false when none is set)."""
    return web.json_response(_m(request).install_password.challenge())


async def backup_info(request: web.Request) -> web.Response:
    """What restoring needs: the app's permissions (approved again if not installed)."""
    from .backups import _read_meta
    from .policy import requested_permissions

    b = request.app[BACKUPS_KEY]
    meta = await asyncio.to_thread(_read_meta, b.path(request.match_info["name"]))
    if not meta:
        raise AppError("This file isn't a AppDock backup")
    rec = meta["record"]
    cfg = rec["definition"]["config"]
    perms = requested_permissions(cfg) + [p for p in rec.get("granted", []) if p.startswith("device:")]
    return web.json_response({
        "slug": meta["slug"], "name": meta["name"], "version": meta["version"],
        "installed": meta["slug"] in _m(request).state.apps,
        "permissions": list(dict.fromkeys(perms)),
    })


async def backup_delete(request: web.Request) -> web.Response:
    request.app[BACKUPS_KEY].delete(request.match_info["name"])
    return web.json_response({"ok": True})


async def backup_download(request: web.Request) -> web.StreamResponse:
    path = request.app[BACKUPS_KEY].path(request.match_info["name"])
    return web.FileResponse(path, headers={
        "Content-Disposition": f'attachment; filename="{path.name}"'})


async def ha_snapshot(request: web.Request) -> web.Response:
    return web.json_response({"names": await request.app[BACKUPS_KEY].snapshot_for_ha()})


async def ha_restore_status(request: web.Request) -> web.Response:
    """The last restore of apps from a Home Assistant backup, until HA has seen it."""
    result = _m(request).state.data.get("ha_restore")
    return web.json_response(result if result and not result.get("seen") else None)


async def ha_restore_seen(request: web.Request) -> web.Response:
    m = _m(request)
    if result := m.state.data.get("ha_restore"):
        result["seen"] = True
        m.state.save()
    return web.json_response({"ok": True})


async def ha_snapshot_remove(request: web.Request) -> web.Response:
    await request.app[BACKUPS_KEY].remove_ha_snapshots()
    return web.json_response({"ok": True})


async def _ingress_session(app: web.Application):
    app[INGRESS_SESSION_KEY] = aiohttp.ClientSession(
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
        cookie_jar=aiohttp.DummyCookieJar(),
    )
    yield
    await app[INGRESS_SESSION_KEY].close()


def create_app(manager: Manager, pairing_files: list[Path] | None = None) -> web.Application:
    app = web.Application(middlewares=[error_middleware, auth_middleware])
    app[APP_KEY] = manager
    app[PAIRING_KEY] = {"files": list(pairing_files or [])}
    app[BACKUPS_KEY] = Backups(manager)
    new_pairing_code(app)
    r = app.router
    r.add_get("/v1/health", health)
    r.add_post("/v1/pair", pair)
    r.add_post("/v1/unpair", unpair)
    r.add_get("/v1/info", info)
    r.add_post("/v1/agent/update", agent_update)
    r.add_get("/v1/install/challenge", install_challenge)
    r.add_post("/v1/host", host)
    r.add_get("/v1/repositories", repositories)
    r.add_post("/v1/repositories", repository_add)
    r.add_delete("/v1/repositories", repository_remove)
    r.add_post("/v1/store/reload", store_reload)
    r.add_get("/v1/store", store_list)
    r.add_get("/v1/store/{slug}", store_app)
    r.add_post("/v1/store/{slug}/validate", store_app_validate)
    r.add_get("/v1/store/{slug}/icon", store_icon)
    r.add_get("/v1/store/{slug}/versions", store_app_versions)
    r.add_get("/v1/apps", apps_list)
    r.add_get("/v1/apps/{slug}", app_info)
    r.add_post("/v1/apps/{slug}/install", app_install)
    r.add_post("/v1/apps/{slug}/update", app_update)
    r.add_get("/v1/apps/{slug}/progress", app_progress)
    r.add_post("/v1/apps/{slug}/cancel", app_cancel)
    r.add_post("/v1/apps/{slug}/uninstall", app_uninstall)
    r.add_post("/v1/apps/{slug}/options", app_options)
    for action in ("start", "stop", "restart"):
        r.add_post(f"/v1/apps/{{slug}}/{action}", _action(action))
    r.add_get("/v1/apps/{slug}/logs", app_logs)
    r.add_post("/v1/apps/{slug}/auto_update", app_auto_update)
    r.add_post("/v1/apps/{slug}/ports", app_ports)
    r.add_post("/v1/apps/{slug}/app_options", app_settings)
    r.add_get("/v1/discovery", discovery)
    r.add_route("*", "/v1/ingress/{token}/{path:.*}", ingress)
    r.add_get("/v1/backups", backups_list)
    r.add_post("/v1/apps/{slug}/backup", backup_create)
    r.add_post("/v1/backups/ha-snapshot", ha_snapshot)
    r.add_delete("/v1/backups/ha-snapshot", ha_snapshot_remove)
    r.add_get("/v1/backups/ha-restore", ha_restore_status)
    r.add_post("/v1/backups/ha-restore/seen", ha_restore_seen)
    r.add_get("/v1/backups/{name}", backup_info)
    r.add_post("/v1/backups/{name}/restore", backup_restore)
    r.add_delete("/v1/backups/{name}", backup_delete)
    r.add_get("/v1/backups/{name}/download", backup_download)
    app.cleanup_ctx.append(_ingress_session)
    return app
