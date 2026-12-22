"""Websocket commands for the Apps sidebar page (admins only)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .api import AgentError, AgentPasswordError
from .const import DOMAIN
from .permissions import describe_permission
from .ingress import panel_url, webui_url


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list)
    websocket_api.async_register_command(hass, ws_flow_done)
    websocket_api.async_register_command(hass, ws_action)
    websocket_api.async_register_command(hass, ws_logs)
    websocket_api.async_register_command(hass, ws_store)
    websocket_api.async_register_command(hass, ws_details)
    websocket_api.async_register_command(hass, ws_install)
    websocket_api.async_register_command(hass, ws_versions)
    websocket_api.async_register_command(hass, ws_add_repository)
    websocket_api.async_register_command(hass, ws_app_options)
    websocket_api.async_register_command(hass, ws_remove_repository)
    websocket_api.async_register_command(hass, ws_app_settings)
    websocket_api.async_register_command(hass, ws_save_settings)
    websocket_api.async_register_command(hass, ws_validate)
    websocket_api.async_register_command(hass, ws_uninstall)
    websocket_api.async_register_command(hass, ws_update)
    websocket_api.async_register_command(hass, ws_progress)
    websocket_api.async_register_command(hass, ws_cancel_install)
    websocket_api.async_register_command(hass, ws_update_all)
    websocket_api.async_register_command(hass, ws_auto_update)
    websocket_api.async_register_command(hass, ws_check_updates)
    websocket_api.async_register_command(hass, ws_backups)
    websocket_api.async_register_command(hass, ws_backup_create)
    websocket_api.async_register_command(hass, ws_backup_info)
    websocket_api.async_register_command(hass, ws_backup_restore)
    websocket_api.async_register_command(hass, ws_backup_delete)


def _coordinator(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data if entries else None


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/flow_done",
    vol.Required("flow_id"): str,
    vol.Optional("slug"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_flow_done(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Finish an "Add app" or "Reconfigure" dialog of the integration page (see app_flow.py).

    The AppDock page calls this once it has installed the app or saved its settings. A
    flow that's gone (the dialog was closed) or isn't AppDock's is ignored.
    """
    flows = hass.config_entries.subentries
    try:
        flow = flows.async_get(msg["flow_id"])
    except data_entry_flow.UnknownFlow:
        connection.send_result(msg["id"], {"done": False})
        return
    entry = hass.config_entries.async_get_entry(flow["handler"][0])
    if entry is None or entry.domain != DOMAIN or flow["step_id"] not in ("user", "reconfigure"):
        connection.send_result(msg["id"], {"done": False})
        return
    await flows.async_configure(msg["flow_id"], {"slug": msg.get("slug", "")})
    connection.send_result(msg["id"], {"done": True})


@websocket_api.websocket_command({vol.Required("type"): "appdock/list"})
@websocket_api.require_admin
@callback
def ws_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_result(msg["id"], {"connected": False, "apps": []})
        return
    apps = []
    for slug, info in sorted(coordinator.data.items(), key=lambda i: i[1]["name"].lower()):
        ingress = info.get("ingress")
        apps.append({
            "slug": slug,
            "name": info["name"],
            "description": info.get("description", ""),
            "version": info["version"],
            "version_latest": info.get("version_latest"),
            "state": info.get("state"),
            "icon": ingress["panel_icon"] if ingress else None,
            "panel": f"/{panel_url(slug)}" if ingress else None,
            "webui": None if ingress else webui_url(hass, info),
            "warnings": info.get("warnings") or [],
            "auto_update": bool(info.get("auto_update")),
            "has_icon": bool(info.get("has_icon")),
            "boot": info.get("boot", "auto"),
            "watchdog": info.get("watchdog", True),
            "ingress_panel": info.get("ingress_panel", True),
            "has_ingress": bool(ingress),
            "url": info.get("url"),
        })
    connection.send_result(msg["id"], {
        "connected": coordinator.last_update_success,
        "entry_id": coordinator.config_entry.entry_id,
        "apps": apps,
    })


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/action",
    vol.Required("slug"): str,
    vol.Required("action"): vol.In(["start", "stop", "restart"]),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_action(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        await coordinator.client.action(msg["slug"], msg["action"])
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    await coordinator.async_refresh()
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/logs",
    vol.Required("slug"): str,
    vol.Optional("lines", default=300): vol.All(int, vol.Range(min=10, max=5000)),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_logs(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        logs = await coordinator.client.logs(msg["slug"], msg["lines"])
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    connection.send_result(msg["id"], {"logs": logs})


@websocket_api.websocket_command({vol.Required("type"): "appdock/store"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_store(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        apps = await coordinator.client.store()
        info = await coordinator.client.info()
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    for app in apps:
        app["permissions_text"] = [describe_permission(p) for p in app["permissions"]]
        app["icon_url"] = f"/api/appdock/icon/{app['slug']}" if app.get("has_icon") else None
    connection.send_result(msg["id"], {
        "apps": apps,
        "disk_free_mb": info.get("disk_free_mb"),
        "repositories": info.get("repositories", []),
    })


@websocket_api.websocket_command({vol.Required("type"): "appdock/details", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_details(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        app = await coordinator.client.store_app(msg["slug"])
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    app["permissions_text"] = [describe_permission(p) for p in app["permissions"]]
    connection.send_result(msg["id"], app)


async def _service(hass, connection, msg, service, data) -> None:
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import HomeAssistantError

    try:
        wants = hass.services.supports_response(DOMAIN, service) is not SupportsResponse.NONE
        result = await hass.services.async_call(
            DOMAIN, service, data, blocking=True, return_response=wants)
    except HomeAssistantError as err:
        # The AppDock page asks for the install password on these codes.
        cause = err.__cause__
        code = cause.code if isinstance(cause, AgentPasswordError) else "failed"
        connection.send_error(msg["id"], code, str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/install",
    vol.Required("slug"): str,
    vol.Optional("approve", default=[]): [str],
    vol.Optional("options"): dict,
    vol.Optional("ports"): {str: vol.Any(None, int)},
    vol.Optional("version"): str,
    vol.Optional("password"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_install(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Install, with default settings or the ones chosen in the install dialog."""
    data = {"slug": msg["slug"], "approve": msg["approve"]}
    for key in ("options", "ports", "version", "password"):
        if key in msg:
            data[key] = msg[key]
    await _service(hass, connection, msg, "install", data)


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/versions", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_versions(hass, connection, msg) -> None:
    """Versions of an app that can be installed on this computer, newest first."""
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't loaded")
        return
    try:
        versions = await coordinator.client.versions(msg["slug"])
    except AgentError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], {"versions": versions})


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/app_settings", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_app_settings(hass, connection, msg) -> None:
    """Everything the Settings dialog needs for an installed app."""
    coordinator = _coordinator(hass)
    if coordinator is None or msg["slug"] not in coordinator.data:
        connection.send_error(msg["id"], "not_found", "This app isn't installed")
        return
    info = coordinator.data[msg["slug"]]
    translations: dict = {}
    try:
        translations = (await coordinator.client.store_app(msg["slug"])).get("translations") or {}
    except AgentError:
        pass  # app no longer in a repository: settings still work, without help text
    connection.send_result(msg["id"], {
        "slug": msg["slug"], "name": info["name"], "schema": info.get("schema"),
        "options": info.get("options") or {}, "ports": info.get("ports") or {},
        "translations": translations,
    })


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/save_settings",
    vol.Required("slug"): str,
    vol.Optional("options"): dict,
    vol.Optional("ports"): {str: vol.Any(None, int)},
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save_settings(hass, connection, msg) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        if "options" in msg:
            await coordinator.client.set_options(msg["slug"], msg["options"])
        if "ports" in msg:
            await coordinator.client.set_ports(msg["slug"], msg["ports"])
    except AgentError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    await coordinator.async_refresh()
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/validate",
    vol.Required("slug"): str,
    vol.Required("options"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_validate(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "validate_options", msg["slug"], msg["options"])


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/uninstall",
    vol.Required("slug"): str,
    vol.Optional("remove_data", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_uninstall(hass, connection, msg) -> None:
    await _service(hass, connection, msg, "uninstall",
                   {"slug": msg["slug"], "remove_data": msg["remove_data"]})


@websocket_api.websocket_command({vol.Required("type"): "appdock/add_repository", vol.Required("url"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_add_repository(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    await _service(hass, connection, msg, "add_repository", {"url": msg["url"]})


async def _agent_call(hass, connection, msg, method: str, *args, refresh: bool = False) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        result = await getattr(coordinator.client, method)(*args)
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    if refresh:
        await coordinator.async_refresh()
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): "appdock/backups"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_backups(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "backups")


@websocket_api.websocket_command({vol.Required("type"): "appdock/backup_create", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_backup_create(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "backup_create", msg["slug"])


@websocket_api.websocket_command({vol.Required("type"): "appdock/backup_info", vol.Required("name"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_backup_info(hass, connection, msg) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        info = await coordinator.client.backup_info(msg["name"])
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    info["permissions_text"] = [describe_permission(p) for p in info["permissions"]]
    connection.send_result(msg["id"], info)


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/backup_restore",
    vol.Required("name"): str,
    vol.Optional("approve", default=[]): [str],
    vol.Optional("password"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_backup_restore(hass, connection, msg) -> None:
    from .api import AgentPermissionError

    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    try:
        client = coordinator.client
        result = await client.backup_restore(
            msg["name"], msg["approve"], await client.password_answer(msg.get("password")))
    except AgentPasswordError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    except (AgentError, AgentPermissionError) as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    await coordinator.async_refresh()
    # A restored app that wasn't installed gets its entry on the integration page.
    from . import _sync_subentries

    _sync_subentries(hass, coordinator.config_entry)
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): "appdock/backup_delete", vol.Required("name"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_backup_delete(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "backup_delete", msg["name"])


@websocket_api.websocket_command({vol.Required("type"): "appdock/update", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "update", msg["slug"], refresh=True)


@websocket_api.websocket_command({vol.Required("type"): "appdock/progress", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_progress(hass, connection, msg) -> None:
    """Download progress of a running install or update, or None (polled by the page)."""
    await _agent_call(hass, connection, msg, "progress", msg["slug"])


@websocket_api.websocket_command({vol.Required("type"): "appdock/cancel_install", vol.Required("slug"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_cancel_install(hass, connection, msg) -> None:
    """Cancel a running install; its appdock/install call then fails with "cancelled"."""
    await _agent_call(hass, connection, msg, "cancel_install", msg["slug"])


@websocket_api.websocket_command({vol.Required("type"): "appdock/update_all"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update_all(hass, connection, msg) -> None:
    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    results = {}
    for slug, info in coordinator.data.items():
        if info.get("version_latest") and info["version_latest"] != info["version"]:
            try:
                await coordinator.client.update(slug)
                results[slug] = "updated"
            except AgentError as err:
                results[slug] = str(err)
    await coordinator.async_refresh()
    connection.send_result(msg["id"], {"results": results})


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/auto_update",
    vol.Required("slug"): str,
    vol.Required("enabled"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_auto_update(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "set_auto_update", msg["slug"], msg["enabled"], refresh=True)


@websocket_api.websocket_command({vol.Required("type"): "appdock/check_updates"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_check_updates(hass, connection, msg) -> None:
    await _agent_call(hass, connection, msg, "reload_store", refresh=True)


@websocket_api.websocket_command({
    vol.Required("type"): "appdock/app_options",
    vol.Required("slug"): str,
    vol.Optional("boot"): vol.In(["auto", "manual"]),
    vol.Optional("watchdog"): bool,
    vol.Optional("auto_update"): bool,
    vol.Optional("ingress_panel"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_app_options(hass, connection, msg) -> None:
    """Start on boot, Watchdog, Auto update, Show in sidebar (like an app's Info tab)."""
    from .ingress import async_update_panels

    coordinator = _coordinator(hass)
    if coordinator is None:
        connection.send_error(msg["id"], "not_loaded", "AppDock isn't connected")
        return
    values = {k: msg[k] for k in ("boot", "watchdog", "auto_update", "ingress_panel") if k in msg}
    try:
        result = await coordinator.client.set_app_options(msg["slug"], **values)
    except AgentError as err:
        connection.send_error(msg["id"], "agent_error", str(err))
        return
    await coordinator.async_refresh()
    if "ingress_panel" in values:
        await async_update_panels(hass, coordinator.data)
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): "appdock/remove_repository", vol.Required("url"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_remove_repository(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    await _service(hass, connection, msg, "remove_repository", {"url": msg["url"]})
