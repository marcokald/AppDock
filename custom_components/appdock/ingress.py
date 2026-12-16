"""App web UIs inside Home Assistant ("ingress"), without exposing app ports.

Browser ──(HA login, session cookie)──► HA view ──(Unix socket)──► agent ──► app

* The sidebar panel asks for a session with the user's normal HA login. HA answers with
  an HttpOnly cookie scoped to the ingress path, valid for 15 minutes; the panel
  refreshes it while it's open.
* The proxy view only forwards requests carrying a valid session cookie.
* The agent then sends the request from its address on the app network, which is the
  address apps accept UI traffic from on HAOS.
"""

from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.core import HomeAssistant, callback

from . import status_page
from .const import DOMAIN
from .proxy import forward_headers, is_websocket, proxy_http, proxy_websocket

_LOGGER = logging.getLogger(__name__)
ADMIN_HEADER = "X-AppDock-Admin"

INGRESS_PREFIX = "/api/appdock/ingress"
COOKIE = "appdock_ingress"
SESSION_TTL = 15 * 60
PANEL_ELEMENT = "appdock-panel"
ASSET_VERSION = "1"  # bump when a file in frontend/ changes (browser cache)
STATIC_URL = "/appdock_static"
# frontend/ again, under a path that changes with ASSET_VERSION: the AppDock page is
# split into ES modules whose relative imports don't carry a ?v= query, so the
# version has to be in the path for every module to be fetched fresh.
VERSIONED_STATIC_URL = f"{STATIC_URL}/v{ASSET_VERSION}"
PANEL_JS_URL = f"{STATIC_URL}/panel.js"
MANAGER_JS_URL = f"{VERSIONED_STATIC_URL}/apps.js"
MANAGER_ELEMENT = "appdock-manager"
MANAGER_URL = "appdock"
DATA_INGRESS = f"{DOMAIN}_ingress"


@dataclass
class Session:
    user_id: str
    user_name: str
    display_name: str
    is_admin: bool
    expires: float


class IngressData:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.http: aiohttp.ClientSession | None = None
        self.socket: str | None = None
        self.token: str | None = None
        self.panels: set[str] = set()

    def client(self) -> aiohttp.ClientSession:
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=self.socket),
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
            )
        return self.http

    def valid_session(self, key: str | None) -> Session | None:
        now = time.monotonic()
        for k in [k for k, s in self.sessions.items() if s.expires < now]:
            self.sessions.pop(k)
        return self.sessions.get(key) if key else None


def panel_url(slug: str) -> str:
    return "app-" + slug.lower().replace("_", "-")


async def async_setup_ingress(hass: HomeAssistant, socket_path: str, token: str) -> IngressData:
    data: IngressData | None = hass.data.get(DATA_INGRESS)
    if data is None:
        data = hass.data[DATA_INGRESS] = IngressData()
        hass.http.register_view(IngressSessionView(hass))
        hass.http.register_view(IngressProxyView(hass))
        hass.http.register_view(IconView(hass))
        hass.http.register_view(BackupDownloadView(hass))
        frontend_dir = str(Path(__file__).parent / "frontend")
        await hass.http.async_register_static_paths([
            StaticPathConfig(STATIC_URL, frontend_dir, False),
            StaticPathConfig(VERSIONED_STATIC_URL, frontend_dir, False),
        ])
    data.socket, data.token = socket_path, token
    return data


async def async_update_panels(hass: HomeAssistant, apps: dict[str, dict[str, Any]]) -> None:
    """One sidebar panel per installed app with a web UI."""
    from homeassistant.components import frontend, panel_custom

    data: IngressData = hass.data[DATA_INGRESS]
    # The "Apps" page: always there while the integration is loaded.
    if MANAGER_URL not in data.panels:
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=MANAGER_URL,
            webcomponent_name=MANAGER_ELEMENT,
            sidebar_title="AppDock",
            sidebar_icon="mdi:puzzle",
            module_url=MANAGER_JS_URL,  # versioned path, see VERSIONED_STATIC_URL
            require_admin=True,
        )
    wanted = {panel_url(slug): (slug, info) for slug, info in apps.items()
              if info.get("ingress") and info.get("ingress_panel", True)}  # "Show in sidebar"
    for url in data.panels - wanted.keys() - {MANAGER_URL}:
        frontend.async_remove_panel(hass, url, warn_if_unknown=False)
    for url, (slug, info) in wanted.items():
        ingress = info["ingress"]
        if url in data.panels:
            continue  # leave existing panels alone: removing one kicks its viewers out
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=url,
            webcomponent_name=PANEL_ELEMENT,
            sidebar_title=ingress["panel_title"],
            sidebar_icon=ingress["panel_icon"],
            module_url=f"{PANEL_JS_URL}?v={ASSET_VERSION}",
            require_admin=ingress.get("panel_admin", True),
            config={"slug": slug, "title": ingress["panel_title"]},
        )
    data.panels = set(wanted) | {MANAGER_URL}


async def async_unload_ingress(hass: HomeAssistant) -> None:
    from homeassistant.components import frontend

    data: IngressData | None = hass.data.get(DATA_INGRESS)
    if data is None:
        return
    for url in data.panels:
        frontend.async_remove_panel(hass, url, warn_if_unknown=False)
    data.panels = set()
    data.sessions.clear()
    data.token = None
    if data.http:
        await data.http.close()
        data.http = None


def _apps(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data.data if entries else {}


def _app_by_token(hass: HomeAssistant, token: str) -> dict[str, Any] | None:
    for info in _apps(hass).values():
        ingress = info.get("ingress")
        if ingress and secrets.compare_digest(ingress["token"], token):
            return info
    return None


class IngressSessionView(HomeAssistantView):
    """POST {slug} with a normal HA login → session cookie + the app's UI path."""

    url = "/api/appdock/ingress_session"
    name = "api:appdock:ingress_session"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def post(self, request: web.Request) -> web.Response:
        user = request["hass_user"]
        body = await request.json()
        info = _apps(self.hass).get(str(body.get("slug")))
        if not info or not info.get("ingress"):
            return self.json_message("This app has no web interface", 404)
        if info["ingress"].get("panel_admin", True) and not user.is_admin:
            return self.json_message("Only administrators can open this app", 403)
        data: IngressData = self.hass.data[DATA_INGRESS]
        key = request.cookies.get(COOKIE)
        session = data.valid_session(key)
        if session is None or session.user_id != user.id:
            key = secrets.token_urlsafe(32)
        data.sessions[key] = Session(
            user_id=user.id, user_name=getattr(user, "name", "") or "",
            display_name=getattr(user, "name", "") or "", is_admin=user.is_admin,
            expires=time.monotonic() + SESSION_TTL,
        )
        response = self.json({"path": info["ingress"]["url"], "expires_in": SESSION_TTL})
        response.set_cookie(
            COOKIE, key, path=INGRESS_PREFIX + "/", httponly=True, samesite="Strict",
            secure=request.secure, max_age=SESSION_TTL,
        )
        return response


class IngressProxyView(HomeAssistantView):
    url = INGRESS_PREFIX + "/{token}/{path:.*}"
    name = "api:appdock:ingress"
    requires_auth = False  # checked with the session cookie instead

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def _handle(self, request: web.Request, token: str, path: str) -> web.StreamResponse:
        data: IngressData = self.hass.data[DATA_INGRESS]
        session = data.valid_session(request.cookies.get(COOKIE))
        if session is None or data.token is None:
            return web.Response(status=401, text="Your session for this app expired. "
                                                 "Reopen the app from the sidebar.")
        info = _app_by_token(self.hass, token)
        if info is None:
            raise web.HTTPNotFound()
        if info["ingress"].get("panel_admin", True) and not session.is_admin:
            raise web.HTTPForbidden()

        headers = forward_headers(request.headers, drop=("authorization", "cookie", ADMIN_HEADER))
        if cookie := _strip_cookie(request.headers.get("Cookie", "")):
            headers["Cookie"] = cookie
        headers.update({
            "Authorization": f"Bearer {data.token}",
            "X-Ingress-Path": f"{INGRESS_PREFIX}/{token}",
            "X-Hass-Source": "core.ingress",
            "X-Remote-User-Id": session.user_id,
            "X-Remote-User-Name": session.user_name,
            "X-Remote-User-Display-Name": session.display_name,
            # Lets the agent show logs and a Start button on its status page to admins.
            ADMIN_HEADER: "1" if session.is_admin else "0",
        })
        url = f"http://agent/v1/ingress/{token}/{path}"
        try:
            if is_websocket(request):
                return await proxy_websocket(request, data.client(), url, headers)
            return await proxy_http(request, data.client(), url, headers)
        except aiohttp.ClientConnectionError as err:
            _LOGGER.warning("Agent not reachable for app UI: %s", err)
            if is_websocket(request):
                return web.Response(status=502, text="The AppDock agent isn't reachable.")
            return web.Response(status=503, text=status_page.render("agent_down"),
                                content_type="text/html", headers={
                                    "X-AppDock-Status": "agent_down", "Cache-Control": "no-store"})

    # OPTIONS is answered by HA's CORS handling.
    get = post = put = delete = patch = head = _handle


class IconView(HomeAssistantView):
    """App icons for the store page (public pictures from the app repositories)."""

    url = "/api/appdock/icon/{slug}"
    name = "api:appdock:icon"
    requires_auth = False  # <img> tags can't send the login token; icons aren't private

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, slug: str) -> web.Response:
        data: IngressData = self.hass.data[DATA_INGRESS]
        if data.token is None or "/" in slug or ".." in slug:
            raise web.HTTPNotFound()
        try:
            async with data.client().get(
                f"http://agent/v1/store/{slug}/icon",
                headers={"Authorization": f"Bearer {data.token}"},
            ) as resp:
                if resp.status != 200:
                    raise web.HTTPNotFound()
                body = await resp.read()
        except aiohttp.ClientError as err:
            raise web.HTTPNotFound() from err
        return web.Response(body=body, content_type="image/png",
                            headers={"Cache-Control": "max-age=86400"})


class BackupDownloadView(HomeAssistantView):
    """Download an app backup. Opened through a signed link (auth/sign_path)."""

    url = "/api/appdock/backup/{name}"
    name = "api:appdock:backup"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        if not request["hass_user"].is_admin:
            raise web.HTTPForbidden()
        data: IngressData = self.hass.data[DATA_INGRESS]
        if data.token is None or "/" in name:
            raise web.HTTPNotFound()
        headers = {"Authorization": f"Bearer {data.token}"}
        url = f"http://agent/v1/backups/{name}/download"
        return await proxy_http(request, data.client(), url, headers)


def _strip_cookie(header: str) -> str:
    """Remove our session cookie before the request reaches the app."""
    if not header:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(header)
    except Exception:  # noqa: BLE001 - malformed cookies: send none
        return ""
    return "; ".join(f"{k}={m.coded_value}" for k, m in jar.items() if k != COOKIE)


@callback
def webui_url(hass: HomeAssistant, info: dict[str, Any]) -> str | None:
    """Turn a webui template like http://[HOST]:[PORT:8080]/ into a link (apps without
    ingress that publish their own port)."""
    import re

    from homeassistant.helpers.network import NoURLAvailableError, get_url
    from yarl import URL

    template = info.get("webui")
    if not template:
        return None
    try:
        host = URL(get_url(hass, allow_external=False, allow_cloud=False)).host
    except NoURLAvailableError:
        return None
    ports = info.get("ports") or {}

    def port(match: re.Match) -> str:
        key = match.group(1)
        published = ports.get(f"{key}/tcp") or ports.get(key)
        if not published:
            raise LookupError
        return str(published)

    try:
        url = re.sub(r"\[PORT:(\d+)\]", port, template)
    except LookupError:
        return None  # port not published: nothing to link to
    ssl = bool((info.get("options") or {}).get("ssl"))
    url = re.sub(r"\[PROTO:\w+\]", "https" if ssl else "http", url)
    return url.replace("[HOST]", host or "localhost")
