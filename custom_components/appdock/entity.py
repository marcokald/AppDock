"""Base entity: one device per installed app."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AppDockCoordinator
from .ingress import panel_url, webui_url


class AppEntity(CoordinatorEntity[AppDockCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: AppDockCoordinator, slug: str, key: str) -> None:
        super().__init__(coordinator)
        self.slug = slug
        self._attr_unique_id = f"{slug}_{key}"
        info = coordinator.data[slug]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, slug)},
            name=info["name"],
            manufacturer="AppDock",
            model="App",
            sw_version=info["version"],
            entry_type=DeviceEntryType.SERVICE,
            # "Visit" on the device page: the app's panel, or its own web port.
            configuration_url=(
                f"homeassistant://{panel_url(slug)}" if info.get("ingress")
                else webui_url(coordinator.hass, info)
            ),
        )

    @property
    def app(self) -> dict[str, Any]:
        return self.coordinator.data[self.slug]

    @property
    def available(self) -> bool:
        return super().available and self.slug in self.coordinator.data


def add_entities_for_new_apps(coordinator, async_add_entities, factory) -> None:
    """Add entities now, and again whenever a newly installed app shows up."""
    known: set[str] = set()

    def _check() -> None:
        # Apps get entities once their entry exists on the integration page, so the
        # device is attached to it; deleted entries free the slug for a reinstall.
        known.intersection_update(coordinator.subentry_by_slug)
        new = [slug for slug in coordinator.data
               if slug not in known and slug in coordinator.subentry_by_slug]
        known.update(new)
        for slug in new:
            # Attach the app's device to its entry on the integration page.
            async_add_entities(
                [factory(coordinator, slug)],
                config_subentry_id=coordinator.subentry_by_slug.get(slug),
            )

    _check()
    coordinator.async_add_listener(_check)
