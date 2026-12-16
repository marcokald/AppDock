"""Polls the agent for app state and forwards app discovery to Home Assistant."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import SOURCE_HASSIO, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AgentAuthError, AgentClient, AgentError
from .const import DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class AppDockCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Data is {app_slug: app_info}."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: AgentClient) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.client = client
        self._seen_discovery: set[str] = set()
        self.subentry_by_slug: dict[str, str] = {}

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            apps = await self.client.apps()
            discovery = await self.client.discovery()
        except AgentAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AgentError as err:
            raise UpdateFailed(str(err)) from err

        self._forward_discovery(discovery)
        await self._report_restore()
        return {app["slug"]: app for app in apps}

    async def _report_restore(self) -> None:
        """Tell the user what happened to the apps after restoring an HA backup."""
        try:
            result = await self.client.ha_restore_status()
        except AgentError:
            return  # not essential: tried again on the next update
        if not result:
            return
        lines = []
        if result.get("restored"):
            lines.append("**Restored:** " + ", ".join(result["restored"]))
        if result.get("removed"):
            lines.append("**Removed** (not in the backup): " + ", ".join(result["removed"]))
        for fail in result.get("failed", []):
            lines.append(f"**Failed:** {fail['slug']}: {fail['error']}")
        lines.append(
            "Each app's state from before the restore was saved as a *before-restore* "
            "snapshot: **Apps → Snapshots**."
        )
        persistent_notification.async_create(
            self.hass, "\n\n".join(lines),
            title="Apps restored from the Home Assistant backup",
            notification_id=f"{DOMAIN}_restore_{result['id']}",
        )
        try:
            await self.client.ha_restore_seen()
        except AgentError:
            pass

    def _forward_discovery(self, messages: list[dict[str, Any]]) -> None:
        """Start the same config flows HA starts for Supervisor discovery (e.g. MQTT)."""
        for msg in messages:
            if msg["uuid"] in self._seen_discovery:
                continue
            self._seen_discovery.add(msg["uuid"])
            _LOGGER.debug("Discovery from %s for %s", msg["addon"], msg["service"])
            # HA's hassio integration adds the app name as "addon"; flows such as MQTT
            # use it for the entry title.
            config = {**msg["config"], "addon": msg.get("addon_name", msg["addon"])}
            discovery_flow.async_create_flow(
                self.hass,
                msg["service"],
                context={"source": SOURCE_HASSIO},
                data=HassioServiceInfo(
                    config=config,
                    name=msg.get("addon_name", msg["addon"]),
                    slug=msg["addon"],
                    uuid=msg["uuid"],
                ),
            )
