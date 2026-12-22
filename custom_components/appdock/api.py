"""Client for the AppDock agent, over its Unix socket."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from typing import Any

import aiohttp

LONG_TIMEOUT = aiohttp.ClientTimeout(total=900)  # image pulls can be slow
SHORT_TIMEOUT = aiohttp.ClientTimeout(total=30)


class AgentError(Exception):
    """Generic agent error."""


class AgentConnectionError(AgentError):
    """The agent socket can't be reached."""


class AgentAuthError(AgentError):
    """Bad token or pairing code."""


class AgentHAUnreachableError(AgentError):
    """The agent can't reach Home Assistant at any of the URLs tried."""


class AgentPermissionError(AgentError):
    """The app needs permissions that weren't approved."""


class AgentNewAppsBlockedError(AgentError):
    """ALLOW_INSTALL=false on the agent: no new apps, whatever is approved."""


PASSWORD_ERRORS = ("password_required", "password_wrong", "password_locked")


class AgentPasswordError(AgentError):
    """INSTALL_PASSWORD on the agent. code: one of PASSWORD_ERRORS."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def password_proof(challenge: dict[str, Any], password: str) -> dict[str, str]:
    """Answer the agent's challenge: proves the password without sending it.

    Slow on purpose (PBKDF2): run it in an executor.
    """
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(challenge["salt"]),
                              int(challenge["iterations"]))
    proof = hmac.new(key, bytes.fromhex(challenge["nonce"]), hashlib.sha256).hexdigest()
    return {"nonce": challenge["nonce"], "proof": proof}


class AgentClient:
    def __init__(self, socket_path: str, token: str | None = None) -> None:
        self._socket_path = socket_path
        self._token = token
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=self._socket_path)
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _request(
        self, method: str, path: str, *, json: Any = None, params: dict | None = None,
        timeout: aiohttp.ClientTimeout = SHORT_TIMEOUT, text: bool = False,
    ) -> Any:
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        try:
            async with self._get_session().request(
                method, f"http://agent{path}", json=json, params=params,
                headers=headers, timeout=timeout,
            ) as resp:
                if resp.status == 401:
                    raise AgentAuthError("The agent rejected the token; pair again")
                if text and resp.status == 200:
                    return await resp.text()
                data = await resp.json(content_type=None)
                if resp.status == 403:
                    if data.get("error") == "invalid_code":
                        raise AgentAuthError("Invalid pairing code")
                    if data.get("error") in PASSWORD_ERRORS:
                        raise AgentPasswordError(data["error"], data.get("message", ""))
                    if data.get("error") == "new_apps_blocked":
                        raise AgentNewAppsBlockedError(data.get("message", ""))
                    raise AgentPermissionError(data.get("message", "Permission required"))
                if resp.status == 400 and data.get("error") == "ha_unreachable":
                    raise AgentHAUnreachableError(data.get("message", ""))
                if resp.status >= 400:
                    raise AgentError(data.get("message") or data.get("error") or str(resp.status))
                return data
        except (aiohttp.ClientConnectionError, FileNotFoundError, TimeoutError) as err:
            raise AgentConnectionError(f"Can't reach the agent at {self._socket_path}: {err}") from err

    # --- pairing / info -------------------------------------------------------
    async def health(self) -> dict:
        return await self._request("GET", "/v1/health")

    async def unpair(self) -> dict:
        return await self._request("POST", "/v1/unpair")

    async def pair(self, code: str, ha_urls: list[str], refresh_token: str,
                   host_ip: str | None = None, ha_url: str | None = None) -> dict:
        """Pair with the agent. ha_url: a URL the user typed, the only one to try."""
        return await self._request(
            "POST", "/v1/pair",
            json={"code": code, "ha_urls": ha_urls, "refresh_token": refresh_token,
                  "host_ip": host_ip, "ha_url": ha_url},
            timeout=LONG_TIMEOUT,
        )

    async def set_host(self, host_ip: str | None, adapters: list[dict] | None = None,
                       time_zone: str | None = None) -> dict:
        return await self._request("POST", "/v1/host", json={
            "host_ip": host_ip, "adapters": adapters, "time_zone": time_zone})

    async def info(self) -> dict:
        return await self._request("GET", "/v1/info")

    async def update_agent(self, version: str) -> dict:
        """Ask the agent to switch itself to this version of its published image."""
        return await self._request("POST", "/v1/agent/update", json={"version": version},
                                   timeout=LONG_TIMEOUT)

    # --- repositories / store -------------------------------------------------
    async def add_repository(self, url: str) -> list[str]:
        return await self._request("POST", "/v1/repositories", json={"url": url}, timeout=LONG_TIMEOUT)

    async def remove_repository(self, url: str) -> list[str]:
        return await self._request("DELETE", "/v1/repositories", json={"url": url})

    async def reload_store(self) -> dict:
        return await self._request("POST", "/v1/store/reload", timeout=LONG_TIMEOUT)

    async def store(self) -> list[dict]:
        return await self._request("GET", "/v1/store")

    async def store_app(self, slug: str) -> dict:
        return await self._request("GET", f"/v1/store/{slug}")

    async def versions(self, slug: str) -> list[str]:
        """Versions that can be installed, newest first (the first is the repository's)."""
        return (await self._request("GET", f"/v1/store/{slug}/versions",
                                    timeout=LONG_TIMEOUT))["versions"]

    async def validate_options(self, slug: str, options: dict) -> dict:
        return await self._request("POST", f"/v1/store/{slug}/validate", json={"options": options})

    # --- apps -----------------------------------------------------------------
    async def apps(self) -> list[dict]:
        return await self._request("GET", "/v1/apps")

    async def install_challenge(self) -> dict:
        return await self._request("GET", "/v1/install/challenge")

    async def password_answer(self, password: str | None) -> dict[str, str] | None:
        """What to send for the install password typed by the user (None: nothing typed)."""
        if not password:
            return None
        challenge = await self.install_challenge()
        if not challenge.get("required"):
            return None
        return await asyncio.get_running_loop().run_in_executor(
            None, password_proof, challenge, password)

    async def install(self, slug: str, **body: Any) -> dict:
        return await self._request(
            "POST", f"/v1/apps/{slug}/install",
            json={k: v for k, v in body.items() if v is not None}, timeout=LONG_TIMEOUT,
        )

    async def progress(self, slug: str) -> dict | None:
        return await self._request("GET", f"/v1/apps/{slug}/progress")

    async def cancel_install(self, slug: str) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/cancel")

    async def update(self, slug: str) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/update", timeout=LONG_TIMEOUT)

    async def uninstall(self, slug: str, remove_data: bool = False) -> dict:
        return await self._request(
            "POST", f"/v1/apps/{slug}/uninstall", json={"remove_data": remove_data},
            timeout=LONG_TIMEOUT,
        )

    async def set_options(self, slug: str, options: dict) -> dict:
        return await self._request(
            "POST", f"/v1/apps/{slug}/options", json={"options": options}, timeout=LONG_TIMEOUT
        )

    async def action(self, slug: str, action: str) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/{action}", timeout=LONG_TIMEOUT)

    async def logs(self, slug: str, tail: int = 200) -> str:
        return await self._request(
            "GET", f"/v1/apps/{slug}/logs", params={"tail": str(tail)}, text=True
        )

    async def discovery(self) -> list[dict]:
        return await self._request("GET", "/v1/discovery")

    # --- backups --------------------------------------------------------------------
    async def backups(self) -> list[dict]:
        return await self._request("GET", "/v1/backups")

    async def backup_create(self, slug: str) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/backup", timeout=LONG_TIMEOUT)

    async def backup_info(self, name: str) -> dict:
        return await self._request("GET", f"/v1/backups/{name}")

    async def backup_restore(self, name: str, approve: list[str],
                             password: dict[str, str] | None = None) -> dict:
        body: dict[str, Any] = {"approve": approve}
        if password:
            body["password"] = password
        return await self._request("POST", f"/v1/backups/{name}/restore",
                                   json=body, timeout=LONG_TIMEOUT)

    async def backup_delete(self, name: str) -> dict:
        return await self._request("DELETE", f"/v1/backups/{name}")

    async def ha_snapshot(self) -> dict:
        return await self._request("POST", "/v1/backups/ha-snapshot", timeout=aiohttp.ClientTimeout(total=3600))

    async def ha_restore_status(self) -> dict | None:
        return await self._request("GET", "/v1/backups/ha-restore")

    async def ha_restore_seen(self) -> dict:
        return await self._request("POST", "/v1/backups/ha-restore/seen")

    async def ha_snapshot_remove(self) -> dict:
        return await self._request("DELETE", "/v1/backups/ha-snapshot")

    async def set_auto_update(self, slug: str, enabled: bool) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/auto_update", json={"enabled": enabled})

    async def set_ports(self, slug: str, ports: dict) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/ports", json={"ports": ports},
                                   timeout=LONG_TIMEOUT)

    async def set_app_options(self, slug: str, **values) -> dict:
        return await self._request("POST", f"/v1/apps/{slug}/app_options", json=values)
