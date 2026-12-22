"""App lifecycle: install, update, configure, start/stop, uninstall."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
import logging
import random
import secrets
import shutil
import time
from typing import Any

from .container import MountContext, build_container_spec, container_name
from .options import dev_paths, device_values, validate
from .install_password import InstallPassword
from .policy import NewAppsBlocked, PolicyError, check_install
from .progress import PullProgress
from .settings import Settings
from .state import State
from .store import AppDefinition, Store
from .versions import installable_versions

# An app whose web interface doesn't answer within this time after starting is reported
# as "not responding" instead of "starting".
STARTING_GRACE_SECONDS = 180

# Install phases that can still be cancelled: before the app's container is set up.
VERSIONS_CACHE_SECONDS = 3600
CANCELLABLE_PHASES = {"preparing", "downloading", "extracting", "building"}

_LOGGER = logging.getLogger(__name__)


class AppError(RuntimeError):
    pass


# Path prefix under which HA serves app UIs. Apps learn it through
# /addons/self/info (ingress_entry) to build their links, as on HAOS.
INGRESS_PREFIX = "/api/appdock/ingress"
DEFAULT_INGRESS_PORT = 8099


# Approving one of these lets the app use device paths written in its settings
# (e.g. Zigbee2MQTT's serial.port), as the Supervisor does on HAOS.
HARDWARE_GRANTS = {"uart", "usb", "gpio", "video", "audio"}


def option_devices(app: AppDefinition, rec: dict[str, Any]) -> list[str]:
    options = rec.get("options") or {}
    found = device_values(app.config.get("schema"), options)
    if HARDWARE_GRANTS & set(rec.get("granted") or []):
        found += dev_paths(options)
    return list(dict.fromkeys(found))


class Manager:
    def __init__(self, settings: Settings, state: State, store: Store, backend, ha) -> None:
        self.settings = settings
        self.state = state
        self.store = store
        self.backend = backend
        self.ha = ha
        self._locks: dict[str, asyncio.Lock] = {}
        self._crashes: dict[str, list[float]] = {}
        self.sizes = None  # registry.SizeCache, set by __main__
        self.registry = None  # registry.RegistryClient, set by __main__
        self._versions: dict[tuple[str, str], tuple[float, list[str]]] = {}
        # Install or update in progress, per app:
        # {"action", "phase", "cancellable", "downloaded", "total"}
        self.progress: dict[str, dict[str, Any]] = {}
        self._install_tasks: dict[str, asyncio.Task] = {}
        self._auto_updating: set[str] = set()
        self._background: set[asyncio.Task] = set()  # keeps running tasks referenced
        self._cancelled: set[str] = set()
        self.install_password = InstallPassword(settings.install_password)
        settings.install_password = ""  # only the derived key is kept

    def _lock(self, slug: str) -> asyncio.Lock:
        return self._locks.setdefault(slug, asyncio.Lock())

    @staticmethod
    def _progress_record(action: str, **values: Any) -> dict[str, Any]:
        cancellable = action == "install" and values.get("phase") in CANCELLABLE_PHASES
        return {"action": action, **values, "cancellable": cancellable}

    def _set_progress(self, slug: str, **values: Any) -> None:
        """Update the progress of a running install or update (not of other actions)."""
        if slug in self.progress and self.progress[slug]["phase"] != "cancelling":
            self.progress[slug] = self._progress_record(self.progress[slug]["action"], **values)

    # --- lookups --------------------------------------------------------------
    def definition(self, slug: str) -> AppDefinition:
        """The store definition, or the snapshot saved at install time."""
        app = self.store.apps.get(slug)
        if app:
            return app
        rec = self.state.apps.get(slug)
        if rec and rec.get("definition"):
            d = rec["definition"]
            return AppDefinition(d["repository"], d["repo_id"], self.settings.repos_dir, d["config"])
        raise AppError(f"Unknown app '{slug}'")

    def record(self, slug: str) -> dict[str, Any]:
        try:
            return self.state.apps[slug]
        except KeyError as err:
            raise AppError(f"App '{slug}' is not installed") from err

    def installed_definition(self, slug: str) -> AppDefinition:
        d = self.record(slug)["definition"]
        path = Path(d["path"]) if d.get("path") else self.settings.repos_dir
        return AppDefinition(d["repository"], d["repo_id"], path, d["config"])

    # --- helpers --------------------------------------------------------------
    def _data_dir(self, slug: str):
        return self.settings.apps_dir / slug

    def _write_options(self, slug: str, options: dict[str, Any]) -> None:
        path = self._data_dir(slug) / "options.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(options, indent=2))

    def _mounts(self, slug: str) -> MountContext:
        s = self.settings
        data = self.backend.host_path(self._data_dir(slug))
        if not data:
            raise AppError(
                f"{s.data_dir} must be a bind mount or volume of the agent container"
            )
        addon_cfg = s.addon_configs_dir / slug
        addon_cfg.mkdir(parents=True, exist_ok=True)
        audio_dir = s.data_dir / "audio"
        if s.audio_available:
            audio_dir.mkdir(parents=True, exist_ok=True)
            (audio_dir / "client.conf").write_text(
                "default-server = unix:/run/audio/pulse.sock\nautospawn = no\n")
            (audio_dir / "asound.conf").write_text(
                "pcm.!default { type pulse }\nctl.!default { type pulse }\n")
        folders = {
            "audio_socket": s.audio_socket,
            "pulse_client": audio_dir / "client.conf",
            "asound": audio_dir / "asound.conf",
            "ha_config": s.ha_config_dir,
            "addon_config": addon_cfg,
            "all_addon_configs": s.addon_configs_dir,
            "share": s.share_dir,
            "media": s.media_dir,
            "ssl": s.ssl_dir,
            "backup": s.backup_dir,
        }
        return MountContext(
            data=data,
            folders={k: self.backend.host_path(v) if v.exists() else None for k, v in folders.items()},
        )

    async def _create_container(self, slug: str, pull: bool = True) -> None:
        rec = self.record(slug)
        app = self.installed_definition(slug)
        spec = build_container_spec(
            app,
            arch=self.settings.arch,
            network=self.settings.app_network,
            token=rec["token"],
            timezone=self.settings.timezone,
            mounts=self._mounts(slug),
            granted=rec["granted"],
            ports=rec.get("ports"),
            devices=list(dict.fromkeys((rec.get("devices") or []) + option_devices(app, rec))),
            supervisor_ip=getattr(self.backend, "own_ip", None),
            ipv6=getattr(self.backend, "ipv6", True),
        )
        if app.needs_build:
            if not await self.backend.image_exists(spec["Image"]):
                _LOGGER.info("Building %s from its Dockerfile", spec["Image"])
                self._set_progress(slug, phase="building")
                await self.backend.build(app.path, spec["Image"], app.build_args(self.settings.arch))
        elif pull or not await self.backend.image_exists(spec["Image"]):
            tracker = PullProgress(self.download_size(app))

            def on_progress(event: dict[str, Any]) -> None:
                tracker.feed(event)
                self._set_progress(slug, **tracker.snapshot())

            self._set_progress(slug, **tracker.snapshot())
            await self.backend.pull(spec["Image"], on_progress=on_progress)
        await self.backend.recreate(container_name(app), spec)

    @staticmethod
    def _snapshot(app: AppDefinition) -> dict[str, Any]:
        return {"repository": app.repository, "repo_id": app.repo_id, "config": app.config,
                "path": str(app.path)}

    async def available_versions(self, slug: str) -> list[str]:
        """Versions of an app that can be installed here, newest (the repository's) first.

        Apps built from a Dockerfile only offer the repository's version.
        """
        app = self.store.apps.get(slug)
        if not app:
            raise AppError(f"Unknown app '{slug}'")
        image = app.image(self.settings.arch)
        if app.needs_build or not image or self.registry is None:
            return [app.version]
        key = (slug, app.version)
        cached = self._versions.get(key)
        if cached and time.monotonic() - cached[0] < VERSIONS_CACHE_SECONDS:
            return cached[1]
        try:
            versions = await installable_versions(
                self.registry, image, app.version, self.settings.arch,
                per_arch="{arch}" in str(app.config.get("image") or ""))
        except Exception as err:  # noqa: BLE001 - registry unreachable: offer the current one
            _LOGGER.debug("Couldn't list versions of %s: %s", slug, err)
            return [app.version]
        if app.version not in versions:
            versions.insert(0, app.version)
        self._versions[key] = (time.monotonic(), versions)
        return versions

    # --- lifecycle ------------------------------------------------------------
    async def install(
        self,
        slug: str,
        approved: list[str],
        options: dict[str, Any] | None = None,
        ports: dict[str, int | None] | None = None,
        devices: list[str] | None = None,
        start: bool = True,
        version: str | None = None,
        password: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """password: the answer to an install password challenge (INSTALL_PASSWORD)."""
        async with self._lock(slug):
            if slug in self.state.apps:
                raise AppError(f"App '{slug}' is already installed")
            if not self.settings.allow_install:
                raise NewAppsBlocked
            app = self.store.apps.get(slug)
            if not app:
                raise AppError(f"Unknown app '{slug}'")
            if version and version != app.version:
                if version not in await self.available_versions(slug):
                    raise AppError(
                        f"Version {version} of {app.config.get('name', slug)} can't be "
                        "installed on this computer")
                # An older image with the repository's current settings and permissions.
                app = dataclasses.replace(app, config={**app.config, "version": version})
            reason = app.unsupported_reason(self.settings.arch)
            if reason:
                raise AppError(f"{slug} can't be installed: {reason}")
            granted = check_install(app.config, approved)
            for dev in devices or []:
                if f"device:{dev}" not in approved:
                    raise PolicyError(f"Approval required for: device:{dev}")
                granted.append(f"device:{dev}")
            merged = {**(app.config.get("options") or {}), **(options or {})}
            clean = validate(app.config.get("schema"), merged)
            # Last: approvals and settings are asked for before the password.
            self.install_password.check(password)
            self.progress[slug] = self._progress_record("install", phase="preparing")
            task = asyncio.ensure_future(
                self._install(slug, app, granted, clean, ports, devices, start))
            self._install_tasks[slug] = task
            try:
                return await task
            except asyncio.CancelledError:
                if slug in self._cancelled:  # cancel(), not a shutdown of the agent
                    raise AppError(
                        f"Installing {app.config.get('name', slug)} was cancelled") from None
                raise
            finally:
                self._install_tasks.pop(slug, None)
                self._cancelled.discard(slug)
                self.progress.pop(slug, None)

    async def cancel_install(self, slug: str) -> None:
        """Stop a running install while it's still downloading or building."""
        task = self._install_tasks.get(slug)
        progress = self.progress.get(slug)
        if task is None or progress is None:
            raise AppError("This app isn't being installed")
        if not progress["cancellable"]:
            raise AppError("The app is already being set up; uninstall it when it's done")
        self._cancelled.add(slug)
        self.progress[slug] = self._progress_record("install", phase="cancelling")
        task.cancel()

    async def _install(
        self, slug: str, app: AppDefinition, granted: list[str], clean: dict[str, Any],
        ports: dict[str, int | None] | None, devices: list[str] | None, start: bool,
    ) -> dict[str, Any]:
        """The part of install() that shows progress: create the container and start it."""
        self.state.apps[slug] = {
            "version": app.version,
            "token": secrets.token_hex(32),
            "granted": granted,
            "options": clean,
            "ports": ports or {},
            "devices": devices or [],
            "definition": self._snapshot(app),
            "ingress_token": secrets.token_urlsafe(32),
            # Same options as an app's Info tab in HA:
            "boot": "manual" if app.config.get("boot") == "manual" else "auto",
            "watchdog": True,
            "ingress_panel": True,
            "user_stopped": not start,
        }
        self._write_options(slug, clean)
        try:
            await self._create_container(slug)
        except asyncio.CancelledError:
            self.state.apps.pop(slug, None)
            await self.backend.remove(container_name(app))  # if it got that far
            raise
        except Exception:
            self.state.apps.pop(slug, None)
            raise
        self.state.save()
        if start:
            self._set_progress(slug, phase="starting")
            await self.backend.start(container_name(app))
        _LOGGER.info("Installed %s %s", slug, app.version)
        return await self.info(slug)

    async def update(self, slug: str) -> dict[str, Any]:
        async with self._lock(slug):
            rec = self.record(slug)
            app = self.store.apps.get(slug)
            if not app:
                raise AppError(f"{slug} is no longer in any repository")
            try:
                check_install(app.config, rec["granted"])
            except PolicyError as err:
                raise PolicyError(
                    f"The new version asks for more access than you approved. {err}. "
                    "Reinstall the app to approve the new permissions."
                ) from err
            was_running = await self.backend.state(container_name(app)) == "started"
            merged = {**(app.config.get("options") or {}), **rec["options"]}
            merged = {k: v for k, v in merged.items() if k in (app.config.get("schema") or merged)}
            rec["options"] = validate(app.config.get("schema"), merged)
            old = dict(rec)
            rec.update(version=app.version, definition=self._snapshot(app))
            self.progress[slug] = self._progress_record("update", phase="preparing")
            try:
                try:
                    await self._create_container(slug)
                except Exception:
                    self.state.apps[slug] = old
                    raise
                self._write_options(slug, rec["options"])
                self.state.save()
                if was_running:
                    self._set_progress(slug, phase="starting")
                    await self.backend.start(container_name(app))
            finally:
                self.progress.pop(slug, None)
            return await self.info(slug)

    async def uninstall(self, slug: str, remove_data: bool = False) -> None:
        async with self._lock(slug):
            app = self.installed_definition(slug)
            await self.backend.remove(container_name(app))
            self.state.apps.pop(slug)
            for name in [n for n, s in self.state.services.items() if s["provider"] == slug]:
                self.state.services.pop(name)
            for uuid in [u for u, d in self.state.discovery.items() if d["addon"] == slug]:
                self.state.discovery.pop(uuid)
            self.state.save()
            if remove_data:
                shutil.rmtree(self._data_dir(slug), ignore_errors=True)
                shutil.rmtree(self.settings.addon_configs_dir / slug, ignore_errors=True)

    async def set_options(self, slug: str, options: dict[str, Any], restart: bool = True) -> dict:
        rec = self.record(slug)
        app = self.installed_definition(slug)
        old_devices = option_devices(app, rec)
        rec["options"] = validate(app.config.get("schema"), options)
        self._write_options(slug, rec["options"])
        self.state.save()
        running = await self.backend.state(container_name(app)) == "started"
        if running and (restart or option_devices(app, rec) != old_devices):
            await self.restart(slug)  # a fresh container picks up options and devices
        elif option_devices(app, rec) != old_devices:
            await self._create_container(slug, pull=False)
        return rec["options"]

    async def set_ports(self, slug: str, ports: dict[str, Any]) -> dict[str, Any]:
        """Change which host ports an app's ports are published on (None = closed)."""
        rec = self.record(slug)
        app = self.installed_definition(slug)
        known = {str(k) for k in (app.config.get("ports") or {})}
        clean: dict[str, int | None] = {}
        for key, value in (ports or {}).items():
            if key not in known:
                raise AppError(f"{key} is not a port of this app")
            if value in (None, "", 0):
                clean[key] = None
                continue
            try:
                port = int(value)
            except (TypeError, ValueError) as err:
                raise AppError(f"{key}: {value} is not a port number") from err
            if not 1 <= port <= 65535:
                raise AppError(f"{key}: {port} is not between 1 and 65535")
            clean[key] = port
        rec["ports"] = clean
        self.state.save()
        if await self.backend.state(container_name(app)) == "started":
            await self.restart(slug)
        else:
            await self._create_container(slug, pull=False)
        return {**(app.config.get("ports") or {}), **clean}

    async def start(self, slug: str) -> None:
        """Start on a fresh container, like the Supervisor does. Apps cache Supervisor
        answers (options, versions) in /tmp, which would otherwise survive a restart."""
        app = self.installed_definition(slug)
        await self._create_container(slug, pull=False)
        await self.backend.start(container_name(app))

    async def stop(self, slug: str) -> None:
        app = self.installed_definition(slug)
        await self.backend.stop(container_name(app), timeout=int(app.config.get("timeout", 10)))

    async def restart(self, slug: str) -> None:
        await self.stop(slug)
        await self.start(slug)

    async def logs(self, slug: str, tail: int = 200) -> str:
        return await self.backend.logs(container_name(self.installed_definition(slug)), tail)

    # --- ingress (app UIs inside HA) ----------------------------------------------
    def ingress(self, slug: str) -> dict[str, Any] | None:
        rec = self.record(slug)
        cfg = self.installed_definition(slug).config
        if not cfg.get("ingress"):
            return None
        changed = False
        if not rec.get("ingress_token"):
            rec["ingress_token"] = secrets.token_urlsafe(32)
            changed = True
        port = cfg.get("ingress_port", DEFAULT_INGRESS_PORT)
        if port == 0:
            # Like the Supervisor: pick a port and tell the app via /addons/self/info.
            if not rec.get("ingress_port"):
                rec["ingress_port"] = random.randint(62000, 65000)
                changed = True
            port = rec["ingress_port"]
        if changed:
            self.state.save()
        entry = f"{INGRESS_PREFIX}/{rec['ingress_token']}"
        return {
            "token": rec["ingress_token"],
            "port": int(port),
            "entry": entry,
            "url": entry + "/",
            "panel_icon": cfg.get("panel_icon", "mdi:puzzle"),
            "panel_title": cfg.get("panel_title") or cfg.get("name", slug),
            "panel_admin": cfg.get("panel_admin", True),
        }

    def slug_by_ingress_token(self, token: str) -> str | None:
        import hmac

        for slug, rec in self.state.apps.items():
            if rec.get("ingress_token") and hmac.compare_digest(rec["ingress_token"], token):
                return slug
        return None

    def ingress_target(self, slug: str) -> str:
        """Base URL of the app's UI, as reached from the agent."""
        app = self.installed_definition(slug)
        ingress = self.ingress(slug)
        if not ingress:
            raise AppError(f"{slug} has no web UI for Home Assistant")
        host = "172.30.32.1" if app.config.get("host_network") else app.hostname
        return f"http://{host}:{ingress['port']}"

    async def app_ip(self, slug: str) -> str:
        """The app's own address, which community apps' web servers listen on."""
        app = self.installed_definition(slug)
        if app.config.get("host_network"):
            # Same as the Supervisor: the app network's gateway, i.e. the host's address
            # on that bridge. Web servers listening there are reachable by the agent and
            # don't clash with services on the host (like a DNS resolver on port 53).
            return await self.backend.network_gateway(self.settings.app_network) or "172.30.32.1"
        ip = await self.backend.ip_address(container_name(app), self.settings.app_network)
        return ip or "0.0.0.0"

    def warnings(self, cfg: dict[str, Any], options: dict[str, Any] | None = None) -> list[str]:
        """Things the user should know before installing or starting."""
        notes = []
        options = options or {}
        certfile = options.get("certfile")
        if options.get("ssl") is True and isinstance(certfile, str) and certfile:
            if not (self.settings.ssl_dir / certfile).is_file():
                notes.append(
                    f"SSL certificate missing, the app may not start: the 'ssl' option is on but "
                    f"{certfile} isn't in the ssl folder. Turn 'ssl' off in Configuration, or "
                    "mount a folder with your certificate at /ssl on the homeassistant-appdock-agent "
                    "(see 'Optional settings' in the README)."
                )
        if cfg.get("audio") and not self.settings.audio_available:
            notes.append(
                "This app uses sound, but no sound server is shared with the agent, "
                "so it can't play audio and may not start. See 'Sound' in the README."
            )
        return notes

    def download_size(self, app: AppDefinition) -> int | None:
        image = app.image(self.settings.arch)
        if not self.sizes or not image:
            return None
        return self.sizes.get(f"{image}:{app.version}:{self.settings.arch}")

    def size_lookups(self) -> list[tuple[str, str, str]]:
        """(image, tag, arch) for every installable app, for the size cache."""
        out = []
        for app in self.store.apps.values():
            if app.unsupported_reason(self.settings.arch) is None:
                out.append((app.image(self.settings.arch), app.version, self.settings.arch))
        return out

    def set_auto_update(self, slug: str, enabled: bool) -> None:
        self.record(slug)["auto_update"] = bool(enabled)
        self.state.save()
        if enabled:
            self.auto_update_soon(slug)  # don't wait for the next update check

    def set_app_options(self, slug: str, **values: Any) -> dict[str, Any]:
        """Start on boot / Watchdog / Auto update / Show in sidebar."""
        rec = self.record(slug)
        if "boot" in values:
            if values["boot"] not in ("auto", "manual"):
                raise AppError("boot must be 'auto' or 'manual'")
            rec["boot"] = values["boot"]
        for key in ("watchdog", "auto_update", "ingress_panel"):
            if key in values:
                rec[key] = bool(values[key])
        self.state.save()
        if values.get("auto_update"):
            self.auto_update_soon(slug)  # don't wait for the next update check
        return {k: rec.get(k) for k in ("boot", "watchdog", "auto_update", "ingress_panel")}

    async def user_start(self, slug: str) -> None:
        self.record(slug)["user_stopped"] = False
        self.state.save()
        await self.start(slug)

    async def user_stop(self, slug: str) -> None:
        self.record(slug)["user_stopped"] = True  # the watchdog leaves it alone
        self.state.save()
        await self.stop(slug)

    async def boot(self) -> None:
        """Agent start (e.g. after a reboot): start apps set to "Start on boot"."""
        for slug, rec in list(self.state.apps.items()):
            if rec.get("boot", "auto") != "auto":
                continue
            app = self.installed_definition(slug)
            try:
                if await self.backend.state(container_name(app)) != "started":
                    _LOGGER.info("Starting %s (start on boot)", slug)
                    rec["user_stopped"] = False
                    await self.start(slug)
            except Exception as err:  # noqa: BLE001 - one app must not block the rest
                _LOGGER.error("Could not start %s: %s", slug, err)
        self.state.save()

    def watchdog_gave_up(self, slug: str) -> bool:
        import time

        now = time.monotonic()
        return len([t for t in self._crashes.get(slug, []) if now - t < 600]) >= 5

    async def ui_status(self, slug: str) -> str:
        """Why an app's web interface doesn't answer: a kind for the status page."""
        if self._lock(slug).locked():
            return "updating"
        app = self.installed_definition(slug)
        st = await self.backend.status(container_name(app))
        if st["state"] == "started":
            young = st["uptime"] is not None and st["uptime"] < STARTING_GRACE_SECONDS
            return "starting" if young or st["health"] == "starting" else "not_responding"
        rec = self.record(slug)
        if self.watchdog_gave_up(slug):
            return "crashed"
        if rec.get("user_stopped") or not rec.get("watchdog", True):
            return "stopped"
        return "restarting"

    async def watchdog(self) -> list[str]:
        """Restart apps that stopped on their own, on a fresh container.

        Gives up after 5 restarts within 10 minutes (a crash loop), like a human would.
        """
        import time

        restarted = []
        now = time.monotonic()
        for slug, rec in list(self.state.apps.items()):
            if rec.get("user_stopped") or not rec.get("watchdog", True):
                continue
            if self._lock(slug).locked():
                continue  # install/update/uninstall in progress
            app = self.installed_definition(slug)
            if await self.backend.state(container_name(app)) == "started":
                continue
            recent = [t for t in self._crashes.get(slug, []) if now - t < 600]
            if len(recent) >= 5:
                if len(recent) == 5:
                    _LOGGER.error("%s keeps stopping; the watchdog gives up. See its log.", slug)
                    recent.append(now)
                self._crashes[slug] = recent
                continue
            self._crashes[slug] = recent + [now]
            _LOGGER.warning("%s stopped unexpectedly; restarting it (watchdog)", slug)
            try:
                await self.start(slug)
                restarted.append(slug)
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Watchdog could not restart %s: %s", slug, err)
        return restarted

    async def auto_update(self) -> list[str]:
        """Update apps that have auto-update on and a newer version in the store."""
        return [slug for slug in list(self.state.apps) if await self._auto_update_one(slug)]

    def auto_update_soon(self, slug: str | None = None) -> None:
        """Run the automatic update of one app (or all) in the background, now."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # not called from the agent's loop (some tests)
            return
        task = asyncio.ensure_future(self._auto_update_one(slug) if slug else self.auto_update())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _auto_update_one(self, slug: str) -> bool:
        if slug in self._auto_updating or slug in self.progress:
            return False  # already being updated (or installed)
        rec = self.state.apps.get(slug)
        latest = self.store.apps.get(slug)
        if not rec or not rec.get("auto_update") or not latest or latest.version == rec["version"]:
            return False
        self._auto_updating.add(slug)
        try:
            await self.update(slug)
        except Exception as err:  # noqa: BLE001 - e.g. new permissions need approval
            _LOGGER.warning("Auto-update of %s skipped: %s", slug, err)
            return False
        finally:
            self._auto_updating.discard(slug)
        _LOGGER.info("Auto-updated %s to %s", slug, latest.version)
        return True

    async def ensure_containers(self) -> None:
        """At startup: recreate containers that disappeared (e.g. after the app network
        was recreated) and start apps that should run."""
        for slug in list(self.state.apps):
            app = self.installed_definition(slug)
            try:
                if await self.backend.state(container_name(app)) == "missing":
                    _LOGGER.info("Recreating container for %s", slug)
                    await self._create_container(slug, pull=False)
                    if app.config.get("boot", "auto") == "auto":
                        await self.backend.start(container_name(app))
            except Exception as err:  # noqa: BLE001 - one app must not block the rest
                _LOGGER.error("Could not restore %s: %s", slug, err)

    async def info(self, slug: str) -> dict[str, Any]:
        rec = self.record(slug)
        app = self.installed_definition(slug)
        latest = self.store.apps.get(slug)
        return {
            "slug": slug,
            "name": app.config.get("name", slug),
            "description": app.config.get("description", ""),
            "version": rec["version"],
            "version_latest": latest.version if latest else rec["version"],
            "state": await self.backend.state(container_name(app)),
            "options": rec["options"],
            "schema": app.config.get("schema"),
            "granted": rec["granted"],
            "ports": {**(app.config.get("ports") or {}), **(rec.get("ports") or {})},
            "hostname": app.hostname,
            "webui": app.config.get("webui"),
            "url": app.config.get("url"),
            "ingress": self.ingress(slug),
            "warnings": self.warnings(app.config, rec["options"]),
            "auto_update": bool(rec.get("auto_update")),
            "boot": rec.get("boot", "auto"),
            "watchdog": rec.get("watchdog", True),
            "ingress_panel": rec.get("ingress_panel", True),
            "has_icon": (latest or app).icon_path() is not None,
        }
