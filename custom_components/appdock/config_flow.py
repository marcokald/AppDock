"""Config flow: find the agent, pair with it, and the "Add app" wizard (subentries)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import (
    AgentAuthError,
    AgentClient,
    AgentConnectionError,
    AgentError,
    AgentHAUnreachableError,
)
from .app_flow import AppSubentryFlow
from .const import (
    CONF_HA_URL,
    CONF_PAIRING_CODE,
    CONF_SOCKET,
    CONF_TOKEN,
    CONF_USER_ID,
    DOMAIN,
    SOCKET_CANDIDATES,
    SUBENTRY_APP,
    SYSTEM_USER_NAME,
)

_LOGGER = logging.getLogger(__name__)


async def _agent_health(socket_path: str) -> dict | None:
    client = AgentClient(socket_path)
    try:
        return await client.health()
    except AgentError:
        return None
    finally:
        await client.close()


async def host_ip(hass: HomeAssistant) -> str | None:
    """The computer's LAN address (HA runs on the host network)."""
    try:
        from homeassistant.components.network import async_get_source_ip

        return await async_get_source_ip(hass)
    except Exception:  # noqa: BLE001 - network integration missing or no IP
        return None


async def ha_url_candidates(hass: HomeAssistant) -> list[str]:
    """URLs the agent might reach HA on; the agent picks the first that works."""
    port = getattr(getattr(hass, "http", None), "server_port", None) or 8123
    scheme = "https" if getattr(hass.config.api, "use_ssl", False) else "http"
    urls = [f"{scheme}://host.docker.internal:{port}"]
    try:
        urls.append(get_url(hass, allow_external=False, allow_cloud=False, allow_ip=True))
    except NoURLAvailableError:
        pass
    try:
        from homeassistant.components.network import async_get_source_ip

        urls.append(f"{scheme}://{await async_get_source_ip(hass)}:{port}")
    except Exception:  # noqa: BLE001 - network integration missing or no IP
        pass
    urls.append(f"{scheme}://172.17.0.1:{port}")  # default Docker bridge gateway
    return list(dict.fromkeys(u.rstrip("/") for u in urls))


class AppDockConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._socket: str | None = None
        self._code: str | None = None
        self._version: str = ""

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_APP: AppSubentryFlow}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Look for the agent in the usual places; fall back to a manual form."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        for socket_path in SOCKET_CANDIDATES:
            if (health := await _agent_health(socket_path)) is not None:
                self._socket = socket_path
                self._version = health.get("version", "")
                self._code = await self.hass.async_add_executor_job(_read_code, socket_path)
                return await self.async_step_confirm()
        return await self.async_step_manual()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Agent found: one click to connect (asks for the code only if there's no file)."""
        errors: dict[str, str] = {}
        placeholders = {"version": self._version, "error": ""}
        if user_input is not None:
            code = self._code or user_input.get(CONF_PAIRING_CODE, "")
            errors, placeholders["error"] = await self._pair(self._socket, code, None)
            if not errors:
                return self.async_create_entry(title="AppDock", data=self._data)
            if errors.get("base") == "invalid_code":
                self._code = None  # stale file; ask the user instead
        schema = vol.Schema({} if self._code else {vol.Required(CONF_PAIRING_CODE): str})
        return self.async_show_form(
            step_id="confirm", data_schema=schema, errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Agent not found automatically: let the user point at it."""
        errors: dict[str, str] = {}
        placeholders = {"error": "", "socket": SOCKET_CANDIDATES[0]}
        if user_input is not None:
            errors, placeholders["error"] = await self._pair(
                user_input[CONF_SOCKET], user_input.get(CONF_PAIRING_CODE, ""),
                user_input.get(CONF_HA_URL),
            )
            if not errors:
                return self.async_create_entry(title="AppDock", data=self._data)
        defaults = user_input or {}
        schema = vol.Schema({
            vol.Required(CONF_SOCKET, default=defaults.get(CONF_SOCKET, SOCKET_CANDIDATES[0])): str,
            vol.Required(CONF_PAIRING_CODE, default=defaults.get(CONF_PAIRING_CODE, "")): str,
            vol.Optional(CONF_HA_URL, description={"suggested_value": defaults.get(CONF_HA_URL)}): str,
        })
        return self.async_show_form(
            step_id="manual", data_schema=schema, errors=errors,
            description_placeholders=placeholders,
        )

    async def _pair(
        self, socket_path: str, code: str, ha_url: str | None
    ) -> tuple[dict[str, str], str]:
        client = AgentClient(socket_path)
        user = None
        try:
            await client.health()
            # Like the Supervisor, the agent gets a system user with a refresh token.
            # It uses it for apps that declare homeassistant_api or auth_api.
            user = await self.hass.auth.async_create_system_user(
                SYSTEM_USER_NAME, group_ids=[GROUP_ID_ADMIN]
            )
            refresh = await self.hass.auth.async_create_refresh_token(user)
            urls = [] if ha_url else await ha_url_candidates(self.hass)
            result = await client.pair(code.strip(), urls, refresh.token,
                                       await host_ip(self.hass), ha_url=ha_url)
        except AgentConnectionError:
            return {"base": "cannot_connect"}, ""
        except AgentAuthError:
            await self._remove_user(user)
            return {"base": "invalid_code"}, ""
        except AgentHAUnreachableError as err:
            await self._remove_user(user)
            return {"base": "ha_unreachable"}, str(err)
        except AgentError as err:
            _LOGGER.exception("Pairing failed")
            await self._remove_user(user)
            return {"base": "unknown"}, str(err)
        finally:
            await client.close()

        self._data = {
            CONF_SOCKET: socket_path,
            CONF_TOKEN: result["token"],
            CONF_USER_ID: user.id,
        }
        return {}, ""

    async def _remove_user(self, user) -> None:
        if user is not None:
            await self.hass.auth.async_remove_user(user)


def _read_code(socket_path: str) -> str | None:
    path = Path(socket_path).parent / "pairing_code"
    try:
        return path.read_text().strip() or None
    except OSError:
        return None
