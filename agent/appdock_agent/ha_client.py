"""Client for the Home Assistant instance the agent is paired with."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiohttp

LOGIN_CLIENT_ID = "http://supervisor/"
_LOGGER = logging.getLogger(__name__)


class HANotConfigured(RuntimeError):
    pass


class HAClient:
    """Talks to HA with a system refresh token created by the integration at pairing.

    This mirrors what the Supervisor does: it trades the refresh token for short-lived
    access tokens on demand.
    """

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.url: str | None = None
        self.refresh_token: str | None = None
        self._access: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self._version: str | None = None
        self._version_at = 0.0

    def configure(self, url: str | None, refresh_token: str | None) -> None:
        self.url = url.rstrip("/") if url else None
        self.refresh_token = refresh_token
        self._access = None
        self._expires = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.url and self.refresh_token)

    async def probe(self, url: str, refresh_token: str | None) -> bool:
        """True if HA answers at `url` and accepts the refresh token."""
        trial = HAClient(self.session)
        trial.configure(url, refresh_token)
        try:
            await asyncio.wait_for(trial.access_token(), timeout=10)
        except (HANotConfigured, aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
            _LOGGER.info("Home Assistant not reachable at %s: %s", url, err)
            return False
        return True

    async def access_token(self) -> str:
        if not self.configured:
            raise HANotConfigured("Home Assistant is not paired with the agent yet")
        async with self._lock:
            if self._access and time.monotonic() < self._expires:
                return self._access
            async with self.session.post(
                f"{self.url}/auth/token",
                data={"grant_type": "refresh_token", "refresh_token": self.refresh_token},
            ) as resp:
                if resp.status != 200:
                    raise HANotConfigured(f"HA rejected the agent's token ({resp.status})")
                data = await resp.json()
            self._access = data["access_token"]
            self._expires = time.monotonic() + int(data.get("expires_in", 1800)) - 60
            return self._access

    async def request(
        self, method: str, path: str, *, params: Any = None, data: bytes | None = None,
        content_type: str | None = None,
    ) -> aiohttp.ClientResponse:
        token = await self.access_token()
        headers = {"Authorization": f"Bearer {token}"}
        if content_type:
            headers["Content-Type"] = content_type
        return await self.session.request(
            method, f"{self.url}{path}", params=params, data=data, headers=headers
        )

    async def validate_login(self, username: str, password: str) -> bool:
        """Check HA user credentials through HA's own login flow (used by /auth)."""
        if not self.url:
            raise HANotConfigured("Home Assistant is not paired with the agent yet")
        async with self.session.post(
            f"{self.url}/auth/login_flow",
            json={
                "client_id": LOGIN_CLIENT_ID,
                "handler": ["homeassistant", None],
                "redirect_uri": LOGIN_CLIENT_ID,
            },
        ) as resp:
            if resp.status != 200:
                return False
            flow = await resp.json()
        async with self.session.post(
            f"{self.url}/auth/login_flow/{flow['flow_id']}",
            json={"client_id": LOGIN_CLIENT_ID, "username": username, "password": password},
        ) as resp:
            if resp.status != 200:
                return False
            result = await resp.json()
        return result.get("type") == "create_entry"

    async def core_version(self) -> str | None:
        """HA's version (cached for 10 minutes); apps show it in their startup banner."""
        now = time.monotonic()
        if self._version and self._version_at > now - 600:
            return self._version
        try:
            resp = await self.request("GET", "/api/config")
            async with resp:
                if resp.status == 200:
                    self._version = (await resp.json()).get("version")
                    self._version_at = now  # only answers are cached, failures retry
        except Exception:  # noqa: BLE001 - informational only; retry next time
            pass
        return self._version

    @property
    def websocket_url(self) -> str:
        assert self.url
        return self.url.replace("http", "ws", 1) + "/api/websocket"
