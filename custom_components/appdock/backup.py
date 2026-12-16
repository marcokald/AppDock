"""Include apps in Home Assistant's own backups.

Right before HA makes a backup, the agent writes a snapshot of every app (plus a
manifest) into .appdock/app_snapshots/ in HA's config folder, so it ends up in HA's
backup. Right after, those files are removed again. When HA restores such a backup,
the agent puts all apps back as they were in it, like Home Assistant OS does, and the
coordinator shows a notification with what was restored.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant

from .api import AgentError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _client(hass: HomeAssistant):
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    return entries[0].runtime_data.client if entries else None


async def async_pre_backup(hass: HomeAssistant) -> None:
    if (client := _client(hass)) is None:
        return
    try:
        result = await client.ha_snapshot()
        _LOGGER.info("Added %d app(s) to the Home Assistant backup", len(result.get("names", [])))
    except AgentError as err:
        # Never block HA's own backup because of the apps.
        _LOGGER.warning("Apps are not included in this backup: %s", err)


async def async_post_backup(hass: HomeAssistant) -> None:
    if (client := _client(hass)) is None:
        return
    try:
        await client.ha_snapshot_remove()
    except AgentError as err:
        _LOGGER.warning("Could not remove the temporary app backups: %s", err)
