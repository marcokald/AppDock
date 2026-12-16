"""Update entity per app, so app updates show up next to HA's own updates."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AppDockConfigEntry
from .api import AgentError, AgentPermissionError
from .entity import AppEntity, add_entities_for_new_apps


async def async_setup_entry(
    hass: HomeAssistant, entry: AppDockConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_entities_for_new_apps(entry.runtime_data, async_add_entities, AppUpdate)


class AppUpdate(AppEntity, UpdateEntity):
    _attr_translation_key = "app_update"
    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(self, coordinator, slug: str) -> None:
        super().__init__(coordinator, slug, "update")

    @property
    def installed_version(self) -> str | None:
        return self.app.get("version")

    @property
    def latest_version(self) -> str | None:
        return self.app.get("version_latest")

    @property
    def auto_update(self) -> bool:
        return bool(self.app.get("auto_update"))

    @property
    def release_url(self) -> str | None:
        return self.app.get("url")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        try:
            await self.coordinator.client.update(self.slug)
        except AgentPermissionError as err:
            raise HomeAssistantError(str(err)) from err
        except AgentError as err:
            raise HomeAssistantError(f"Update of {self.app['name']} failed: {err}") from err
        await self.coordinator.async_request_refresh()
