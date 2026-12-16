"""The "Add app" and "Reconfigure" buttons on the integration page open the AppDock page.

Home Assistant draws the integration page itself, so instead of a second, form-based
installer these flows send you to the AppDock page (the app store, or the app's
Configuration tab), as an external step. When the page has installed the app or saved
its settings, it calls the `appdock/flow_done` websocket command, which finishes the
flow and closes the dialog.

The subentry for a new app isn't created here: AppDock adds one for every installed app
when it refreshes (see `_sync_subentries`).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

from homeassistant.config_entries import ConfigEntryState, ConfigSubentryFlow, SubentryFlowResult

from .ingress import MANAGER_URL


class AppSubentryFlow(ConfigSubentryFlow):
    """Hand "Add app" and "Reconfigure" over to the AppDock page."""

    def __init__(self) -> None:
        self._slug: str | None = None

    def _loaded(self) -> bool:
        return self._get_entry().state is ConfigEntryState.LOADED

    def _page_url(self, **query: str) -> str:
        return f"/{MANAGER_URL}?{urlencode({**query, 'flow': self.flow_id}, quote_via=quote)}"

    def _app_name(self) -> str:
        info = self._get_entry().runtime_data.data.get(self._slug or "") or {}
        return info.get("name") or self._slug or "The app"

    # --- add -------------------------------------------------------------------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        if user_input is not None:  # sent by the AppDock page once the app is installed
            self._slug = user_input.get("slug")
            return self.async_external_step_done(next_step_id="installed")
        return self.async_external_step(step_id="user", url=self._page_url(tab="store"))

    async def async_step_installed(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        await self._get_entry().runtime_data.async_refresh()
        return self.async_abort(reason="app_installed",
                                description_placeholders={"app": self._app_name()})

    # --- change the settings of an installed app -------------------------------------
    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if not self._loaded():
            return self.async_abort(reason="not_loaded")
        self._slug = self._get_reconfigure_subentry().data["slug"]
        if self._slug not in self._get_entry().runtime_data.data:
            return self.async_abort(reason="not_installed")
        if user_input is not None:  # sent by the AppDock page once the settings are saved
            return self.async_external_step_done(next_step_id="reconfigured")
        return self.async_external_step(
            step_id="reconfigure",
            url=self._page_url(app=self._slug, tab="configuration"),
            description_placeholders={"app": self._app_name()},
        )

    async def async_step_reconfigured(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        await self._get_entry().runtime_data.async_refresh()
        return self.async_abort(reason="reconfigure_successful",
                                description_placeholders={"app": self._app_name()})
