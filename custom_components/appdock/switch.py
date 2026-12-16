"""Switch to start and stop an app."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AppDockConfigEntry
from .api import AgentError
from .entity import AppEntity, add_entities_for_new_apps


async def async_setup_entry(
    hass: HomeAssistant, entry: AppDockConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_entities_for_new_apps(entry.runtime_data, async_add_entities, AppRunningSwitch)


class AppRunningSwitch(AppEntity, SwitchEntity):
    _attr_translation_key = "running"

    def __init__(self, coordinator, slug: str) -> None:
        super().__init__(coordinator, slug, "running")

    @property
    def is_on(self) -> bool:
        return self.app.get("state") == "started"

    async def _action(self, action: str) -> None:
        try:
            await self.coordinator.client.action(self.slug, action)
        except AgentError as err:
            raise HomeAssistantError(f"Could not {action} {self.app['name']}: {err}") from err
        # The agent confirmed the action; reflect it now instead of after the next poll.
        self.app["state"] = "started" if action == "start" else "stopped"
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._action("start")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._action("stop")
