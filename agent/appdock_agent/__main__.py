"""Entry point: python -m appdock_agent"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from pathlib import Path

import aiohttp
from aiohttp import web

from . import __version__, ha_api, self_update, supervisor_api
from .docker_backend import DockerBackend
from .ha_client import HAClient
from .manager import Manager
from .registry import RegistryClient, SizeCache, fill_sizes
from .settings import Settings
from .state import State
from .store import Store

_LOGGER = logging.getLogger("appdock_agent")
SUPERVISOR_IP = "172.30.32.2"  # the Supervisor's address on HAOS
WATCHDOG_SECONDS = 20
SOCKET_CHECK_SECONDS = 5
UPDATE_CHECK_SECONDS = int(os.environ.get("UPDATE_CHECK_HOURS", "6")) * 3600


async def run() -> None:
    settings = Settings()
    os.environ.pop("INSTALL_PASSWORD", None)  # Manager keeps only a key derived from it
    for folder in (settings.apps_dir, settings.addon_configs_dir, settings.repos_dir,
                   settings.local_apps_dir):
        folder.mkdir(parents=True, exist_ok=True)

    state = State(settings.state_file)
    if "TZ" not in os.environ and state.data["ha"].get("time_zone"):
        settings.timezone = state.data["ha"]["time_zone"]
    backend = DockerBackend(settings.docker_url)
    await backend.load_own_mounts(settings.app_network)
    await self_update.collect_helpers(backend.docker)  # after switching versions

    session = aiohttp.ClientSession()
    ha = HAClient(session)
    ha.configure(state.data["ha"].get("url"), state.data["ha"].get("refresh_token"))

    store = Store(settings.repos_dir, settings.arch)
    store.local_dir = settings.local_apps_dir
    manager = Manager(settings, state, store, backend, ha)

    # Serve the HA API on Unix sockets only, readable by their owner (root in HA).
    # Default: inside HA's config folder, so the HA container needs no extra mount.
    sockets = settings.socket_paths()
    if not sockets:
        raise SystemExit(
            "Nowhere to put the agent socket: mount HA's config folder at "
            f"{settings.ha_config_dir} (recommended) or a shared volume at "
            f"{settings.socket_path.parent}."
        )
    for sock in sockets:
        sock.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(sock.parent, 0o700)
    ha_app = ha_api.create_app(manager, pairing_files=[s.parent / "pairing_code" for s in sockets])
    ha_runner = web.AppRunner(ha_app)
    await ha_runner.setup()
    sites: dict[Path, tuple[web.UnixSite, int]] = {}

    async def listen(sock: Path) -> None:
        sock.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(sock.parent, 0o700)
        if sock.exists() or sock.is_symlink():
            sock.unlink()
        site = web.UnixSite(ha_runner, str(sock))
        await site.start()
        os.chmod(sock, 0o600)
        sites[sock] = (site, sock.stat().st_ino)
        _LOGGER.info("Listening for Home Assistant on %s", sock)

    for sock in sockets:
        await listen(sock)

    async def keep_sockets() -> None:
        """Recreate a socket that disappeared, e.g. when HA restored a backup over
        its config folder (which removes .appdock), and put the apps back
        as they were in a restored HA backup."""
        while True:
            await asyncio.sleep(SOCKET_CHECK_SECONDS)
            for sock in sockets:
                old_site, inode = sites[sock]
                try:
                    if sock.stat().st_ino == inode:
                        continue
                except OSError:
                    pass
                _LOGGER.warning("%s was removed (restored Home Assistant backup?); recreating it", sock)
                try:
                    await old_site.stop()
                    await listen(sock)
                    ha_api.new_pairing_code(ha_app)
                except Exception:  # noqa: BLE001 - keep trying on the next round
                    _LOGGER.exception("Couldn't recreate %s", sock)
            try:
                await ha_app[ha_api.BACKUPS_KEY].check_ha_restore()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Restoring apps from a Home Assistant backup failed")

    socket_task = asyncio.create_task(keep_sockets())

    sup_runner = web.AppRunner(supervisor_api.create_app(manager))
    await sup_runner.setup()
    await web.TCPSite(sup_runner, "0.0.0.0", settings.supervisor_port).start()

    _LOGGER.info(
        "AppDock agent %s running (arch %s, network %s)",
        __version__, settings.arch, settings.app_network,
    )
    if backend.own_ip != SUPERVISOR_IP:
        _LOGGER.warning(
            "The agent's address on the app network is %s, not %s. Some apps only accept "
            "web UI requests from %s. Is another container using that address?",
            backend.own_ip, SUPERVISOR_IP, SUPERVISOR_IP,
        )
    # Load the store, restore app containers, look up download sizes and check for
    # updates in the background, so the socket is available immediately.
    manager.sizes = SizeCache(settings.data_dir / "cache" / "sizes.json")
    registry_session = aiohttp.ClientSession(trust_env=True)
    registry = RegistryClient(registry_session)
    manager.registry = registry

    async def watchdog() -> None:
        await manager.boot()  # start apps set to "Start on boot"
        while True:
            await asyncio.sleep(WATCHDOG_SECONDS)
            await manager.watchdog()

    watchdog_task = asyncio.create_task(watchdog())

    async def maintenance() -> None:
        await store.reload(state.repositories, fetch=True)
        while True:
            await fill_sizes(registry, manager.sizes, manager.size_lookups())
            await manager.auto_update()
            await asyncio.sleep(UPDATE_CHECK_SECONDS)
            await store.reload(state.repositories, fetch=True)

    maintenance_task = asyncio.create_task(maintenance())

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()

    maintenance_task.cancel()
    watchdog_task.cancel()
    socket_task.cancel()
    await registry_session.close()
    await ha_runner.cleanup()
    await sup_runner.cleanup()
    await session.close()
    await backend.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    asyncio.run(run())


if __name__ == "__main__":
    main()
