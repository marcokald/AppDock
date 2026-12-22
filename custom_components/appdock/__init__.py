"""AppDock: install Home Assistant apps on a Home Assistant Container install."""

from __future__ import annotations

import asyncio
import logging
from types import MappingProxyType
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import AgentClient, AgentError, AgentPermissionError
from .const import CONF_SOCKET, CONF_TOKEN, CONF_USER_ID, DOMAIN, SUBENTRY_APP
from .coordinator import AppDockCoordinator
from .ingress import async_setup_ingress, async_unload_ingress, async_update_panels
from .websocket import async_register_commands

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SWITCH, Platform.UPDATE]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type AppDockConfigEntry = ConfigEntry[AppDockCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    _register_services(hass)
    async_register_commands(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AppDockConfigEntry) -> bool:
    client = AgentClient(entry.data[CONF_SOCKET], entry.data[CONF_TOKEN])
    coordinator = AppDockCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    _sync_subentries(hass, entry)
    coordinator.subentry_by_slug = _app_subentries(entry)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await _check_agent_version(hass, entry, client)
    await async_setup_ingress(hass, entry.data[CONF_SOCKET], entry.data[CONF_TOKEN])
    await _send_host_network(hass, client)
    await async_update_panels(hass, coordinator.data)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _integration_version(hass: HomeAssistant) -> str:
    from homeassistant.loader import async_get_integration

    return str((await async_get_integration(hass, DOMAIN)).version)


async def _check_agent_version(
    hass: HomeAssistant, entry: AppDockConfigEntry, client: AgentClient,
) -> None:
    """Make the agent the same version as this integration, or show a repair issue
    when it can't be and the agent is older than this integration needs."""
    try:
        version = (await client.health()).get("version", "0")
    except AgentError:
        return
    _agent_version_issue(hass, version)
    wanted = await _integration_version(hass)
    if version != wanted:
        entry.async_create_background_task(
            hass, _match_agent_version(hass, client, version, wanted), "appdock_agent_version")


AGENT_SWITCH_TIMEOUT = 300  # seconds: download the new image and restart the agent


async def _match_agent_version(
    hass: HomeAssistant, client: AgentClient, current: str, wanted: str,
) -> None:
    """Ask the agent to switch to the integration's version, then wait for it."""
    try:
        result = await client.update_agent(wanted)
    except AgentError as err:  # an agent older than 0.1.2, or one built from source
        _LOGGER.info("The AppDock agent (%s) stays as it is, not %s: %s", current, wanted, err)
        return
    if not result.get("started"):
        return
    _LOGGER.info("Switching the AppDock agent from %s to %s", current, wanted)
    for _ in range(AGENT_SWITCH_TIMEOUT // 5):
        await asyncio.sleep(5)
        try:
            version = (await client.health()).get("version", "0")
        except AgentError:
            continue  # restarting
        if version == wanted:
            _LOGGER.info("The AppDock agent now runs version %s", version)
            _agent_version_issue(hass, version)
            return
    _LOGGER.warning("The AppDock agent didn't switch to %s; see the agent's log", wanted)


def _agent_version_issue(hass: HomeAssistant, version: str) -> None:
    """Show a repair issue while the agent is older than this integration needs."""
    from awesomeversion import AwesomeVersion

    from homeassistant.helpers import issue_registry as ir

    from .const import MIN_AGENT_VERSION

    if AwesomeVersion(version) < AwesomeVersion(MIN_AGENT_VERSION):
        ir.async_create_issue(
            hass, DOMAIN, "agent_outdated", is_fixable=False,
            severity=ir.IssueSeverity.WARNING, translation_key="agent_outdated",
            translation_placeholders={"version": version, "required": MIN_AGENT_VERSION},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, "agent_outdated")


async def _send_host_network(hass: HomeAssistant, client: AgentClient) -> None:
    """Tell the agent the computer's network interfaces. HA runs on the host network,
    so it sees them; apps ask the Supervisor API for them (AdGuard binds to them)."""
    from .config_flow import host_ip

    adapters: list[dict] = []
    try:
        from homeassistant.components.network import async_get_adapters

        for a in await async_get_adapters(hass):
            adapters.append({
                "name": a["name"], "enabled": a["enabled"], "default": a["default"],
                "ipv4": [dict(i) for i in a["ipv4"]], "ipv6": [
                    {"address": i["address"], "network_prefix": i["network_prefix"]} for i in a["ipv6"]],
            })
    except Exception as err:  # noqa: BLE001 - network integration missing
        _LOGGER.debug("No network adapters from HA: %s", err)
    try:
        await client.set_host(await host_ip(hass), adapters, hass.config.time_zone)
    except AgentError as err:
        _LOGGER.debug("Could not send the host network to the agent: %s", err)


def _app_subentries(entry: ConfigEntry) -> dict[str, str]:
    """{app slug: subentry id}"""
    return {
        sub.data["slug"]: sub_id
        for sub_id, sub in entry.subentries.items()
        if sub.subentry_type == SUBENTRY_APP
    }


def _sync_subentries(hass: HomeAssistant, entry: AppDockConfigEntry) -> None:
    """Make the list of apps on the integration page match what the agent runs.

    Apps installed another way (for example with an action) get an entry; entries for
    apps that are no longer installed are dropped.
    """
    installed = entry.runtime_data.data
    existing = _app_subentries(entry)
    for slug, info in installed.items():
        if slug not in existing:
            hass.config_entries.async_add_subentry(entry, ConfigSubentry(
                data=MappingProxyType({"slug": slug}), subentry_type=SUBENTRY_APP,
                title=info["name"], unique_id=slug,
            ))
    for slug, sub_id in existing.items():
        if slug not in installed:
            hass.config_entries.async_remove_subentry(entry, sub_id)


async def _async_entry_updated(hass: HomeAssistant, entry: AppDockConfigEntry) -> None:
    """An app was added or deleted on the integration page.

    Handled in place, without reloading the integration: a reload would briefly remove
    the sidebar panels, and HA navigates away from a panel that disappears (e.g. the
    Apps page right after installing an app).
    """
    coordinator = entry.runtime_data
    before = coordinator.subentry_by_slug
    now = _app_subentries(entry)
    for slug in set(before) - set(now):
        # Deleting an app's entry uninstalls it. Its data is kept, so reinstalling
        # picks up where it left off; the uninstall action can remove data too.
        if slug in coordinator.data:
            try:
                await coordinator.client.uninstall(slug, remove_data=False)
            except AgentError as err:
                _LOGGER.warning("Could not uninstall %s: %s", slug, err)
    if set(before) == set(now):
        return
    coordinator.subentry_by_slug = now
    await coordinator.async_refresh()  # adds entities for new apps (see entity.py)
    await async_update_panels(hass, coordinator.data)

async def async_unload_entry(hass: HomeAssistant, entry: AppDockConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await async_unload_ingress(hass)
        await entry.runtime_data.client.close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the system user the agent used to call HA, and unpair the agent so a
    new setup can pair by itself again. Apps keep running."""
    if (user := await hass.auth.async_get_user(entry.data[CONF_USER_ID])) is not None:
        await hass.auth.async_remove_user(user)
    client = AgentClient(entry.data[CONF_SOCKET], entry.data[CONF_TOKEN])
    try:
        await client.unpair()
    except Exception as err:  # noqa: BLE001 - the agent may be gone already
        _LOGGER.info("Couldn't unpair the agent (%s); a new setup needs the code "
                     "from its log", err)
    finally:
        await client.close()


# --- services --------------------------------------------------------------------
SLUG = vol.Required("slug")


def _coordinator(hass: HomeAssistant) -> AppDockCoordinator:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError("AppDock is not set up")
    return entries[0].runtime_data


def _register_services(hass: HomeAssistant) -> None:
    async def call(fn, *args, **kwargs) -> Any:
        try:
            return await fn(*args, **kwargs)
        except AgentPermissionError as err:
            raise ServiceValidationError(
                f"{err}. Add these to 'approve' to install the app with that access."
            ) from err
        except AgentError as err:
            raise HomeAssistantError(str(err)) from err

    async def list_store(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        apps = await call(c.client.store)
        query = (service.data.get("search") or "").lower()
        return {"apps": [
            {k: a[k] for k in ("slug", "name", "description", "version", "installable",
                               "unsupported_reason", "permissions", "installed")}
            for a in apps
            if not query or query in a["name"].lower() or query in a["description"].lower()
        ]}

    async def app_details(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        return await call(c.client.store_app, service.data["slug"])

    async def install(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        result = await call(
            c.client.install,
            service.data["slug"],
            approve=service.data.get("approve", []),
            options=service.data.get("options"),
            ports=service.data.get("ports"),
            devices=service.data.get("devices"),
            version=service.data.get("version"),
            password=await call(c.client.password_answer, service.data.get("password")),
        )
        await c.async_refresh()
        _sync_subentries(hass, c.config_entry)
        return result

    async def uninstall(service: ServiceCall) -> None:
        c = _coordinator(hass)
        slug = service.data["slug"]
        await call(c.client.uninstall, slug, service.data.get("remove_data", False))
        await c.async_refresh()
        _sync_subentries(hass, c.config_entry)

    async def set_options(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        result = await call(c.client.set_options, service.data["slug"], service.data["options"])
        await c.async_request_refresh()
        return {"options": result}

    async def logs(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        return {"logs": await call(c.client.logs, service.data["slug"], service.data.get("lines", 200))}

    async def add_repository(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        return {"repositories": await call(c.client.add_repository, service.data["url"])}

    async def remove_repository(service: ServiceCall) -> ServiceResponse:
        c = _coordinator(hass)
        return {"repositories": await call(c.client.remove_repository, service.data["url"])}

    async def reload_store(service: ServiceCall) -> None:
        await call(_coordinator(hass).client.reload_store)

    reg = hass.services.async_register
    reg(DOMAIN, "list_store", list_store,
        vol.Schema({vol.Optional("search"): cv.string}), SupportsResponse.ONLY)
    reg(DOMAIN, "app_details", app_details, vol.Schema({SLUG: cv.string}), SupportsResponse.ONLY)
    reg(DOMAIN, "install", install, vol.Schema({
        SLUG: cv.string,
        vol.Optional("approve", default=[]): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("options"): dict,
        vol.Optional("ports"): {cv.string: vol.Any(None, cv.port)},
        vol.Optional("devices"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("version"): cv.string,
        vol.Optional("password"): cv.string,
    }), SupportsResponse.OPTIONAL)
    reg(DOMAIN, "uninstall", uninstall, vol.Schema({
        SLUG: cv.string, vol.Optional("remove_data", default=False): cv.boolean,
    }))
    reg(DOMAIN, "set_options", set_options, vol.Schema({
        SLUG: cv.string, vol.Required("options"): dict,
    }), SupportsResponse.OPTIONAL)
    reg(DOMAIN, "logs", logs, vol.Schema({
        SLUG: cv.string, vol.Optional("lines", default=200): cv.positive_int,
    }), SupportsResponse.ONLY)
    reg(DOMAIN, "add_repository", add_repository,
        vol.Schema({vol.Required("url"): cv.url}), SupportsResponse.OPTIONAL)
    reg(DOMAIN, "remove_repository", remove_repository,
        vol.Schema({vol.Required("url"): cv.string}), SupportsResponse.OPTIONAL)
    reg(DOMAIN, "reload_store", reload_store)
