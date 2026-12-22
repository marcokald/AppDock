"""App backups: one .tar.gz per app with its data, config folder and settings.

Two locations:
* <data>/backups: backups you make from the Apps page.
* <HA config>/.appdock/app_snapshots: a snapshot of every app made right before
  Home Assistant makes its own backup, plus manifest.json listing them, so HA's
  backup contains your apps too. It's removed again afterwards.

Restoring an HA backup works like on Home Assistant OS: when the agent finds a
manifest.json it didn't just write, HA restored a backup, and the agent puts every app
back as it was in that backup (data, settings, version) and removes apps that weren't
in it. Before changing or removing an app, it takes a "before-restore" snapshot of it,
so nothing is lost.
"""

from __future__ import annotations

import asyncio
import fnmatch
import io
import json
import logging
import re
import secrets
import shutil
import tarfile
import time
from pathlib import Path
from typing import Any

from .container import container_name
from .manager import AppError, Manager
from .install_password import InstallPasswordError
from .policy import NewAppsBlocked, PolicyError, check_install
from .store import AppDefinition

_LOGGER = logging.getLogger(__name__)
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.tar\.gz$")
FORMAT_VERSION = 1
MANIFEST = "manifest.json"
# HA extracts a backup before it starts; give it this long to finish writing files.
RESTORE_SETTLE_SECONDS = 120


class Backups:
    def __init__(self, manager: Manager) -> None:
        self.m = manager
        self._lock = asyncio.Lock()

    # --- locations ------------------------------------------------------------------
    @property
    def own_dir(self) -> Path:
        return self.m.settings.data_dir / "backups"

    @property
    def ha_dir(self) -> Path | None:
        cfg = self.m.settings.ha_config_dir
        # Not called "backups": HA's restore skips every folder with that name.
        return cfg / ".appdock" / "app_snapshots" if cfg.is_dir() else None

    def _dirs(self) -> list[tuple[str, Path]]:
        dirs = [("apps", self.own_dir)]
        if self.ha_dir:
            dirs.append(("home_assistant", self.ha_dir))
        return dirs

    def path(self, name: str) -> Path:
        if not NAME_RE.match(name):
            raise AppError("Invalid backup name")
        for _, folder in self._dirs():
            if (folder / name).is_file():
                return folder / name
        raise AppError(f"Backup {name} not found")

    # --- list -------------------------------------------------------------------------
    def list(self) -> list[dict[str, Any]]:
        items = []
        for location, folder in self._dirs():
            if not folder.is_dir():
                continue
            for file in folder.glob("*.tar.gz"):
                meta = _read_meta(file)
                if not meta:
                    continue
                items.append({
                    "name": file.name,
                    "location": location,
                    "slug": meta["slug"],
                    "app_name": meta["name"],
                    "version": meta["version"],
                    "created": meta["created"],
                    "size": file.stat().st_size,
                })
        return sorted(items, key=lambda i: i["created"], reverse=True)

    # --- create ---------------------------------------------------------------------
    async def create(self, slug: str, folder: Path | None = None, prefix: str = "") -> dict[str, Any]:
        async with self._lock:
            rec = self.m.record(slug)
            app = self.m.installed_definition(slug)
            folder = folder or self.own_dir
            folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = folder / f"{prefix}{slug}_{stamp}.tar.gz"

            cold = app.config.get("backup") == "cold"
            running = await self.m.backend.state(container_name(app)) == "started"
            was_running = cold and running
            if was_running:
                await self.m.stop(slug)
            try:
                meta = {
                    "format": FORMAT_VERSION,
                    "slug": slug,
                    "name": app.config.get("name", slug),
                    "version": rec["version"],
                    "created": time.time(),
                    "running": running,
                    "record": {k: v for k, v in rec.items() if k not in ("token", "ingress_token")},
                }
                excludes = list(app.config.get("backup_exclude") or [])
                await asyncio.to_thread(
                    _write_tar, target, meta,
                    self.m.settings.apps_dir / slug,
                    self.m.settings.addon_configs_dir / slug,
                    excludes,
                )
            finally:
                if was_running:
                    await self.m.start(slug)
            _LOGGER.info("Backed up %s to %s", slug, target.name)
            return {"name": target.name, "size": target.stat().st_size}

    async def snapshot_for_ha(self) -> list[str]:
        """Called right before Home Assistant makes a backup."""
        if not self.ha_dir:
            return []
        await self.remove_ha_snapshots()
        backup_id = secrets.token_hex(8)
        # Remember the id, so the manifest we're writing isn't mistaken for a restore.
        self.m.state.data["ha_backup_pending"] = backup_id
        self.m.state.save()
        names, apps = [], []
        for slug in list(self.m.state.apps):
            try:
                name = (await self.create(slug, self.ha_dir))["name"]
                names.append(name)
                apps.append({"slug": slug, "file": name})
            except Exception as err:  # noqa: BLE001 - one app must not break HA's backup
                _LOGGER.error("Could not back up %s for Home Assistant: %s", slug, err)
        (self.ha_dir / MANIFEST).write_text(json.dumps(
            {"format": FORMAT_VERSION, "id": backup_id, "created": time.time(), "apps": apps}))
        return names

    async def remove_ha_snapshots(self) -> None:
        """Called after Home Assistant's backup: the snapshots are in it now."""
        if self.ha_dir and self.ha_dir.is_dir():
            for file in self.ha_dir.glob("*.tar.gz"):
                file.unlink(missing_ok=True)
            (self.ha_dir / MANIFEST).unlink(missing_ok=True)
        if self.m.state.data.pop("ha_backup_pending", None):
            self.m.state.save()

    # --- restoring a Home Assistant backup --------------------------------------------
    async def check_ha_restore(self) -> dict[str, Any] | None:
        """Apply a restored HA backup's apps once. Called every few seconds."""
        if not self.ha_dir or not (manifest_file := self.ha_dir / MANIFEST).is_file():
            return None
        if (self.m.settings.ha_config_dir / ".HA_RESTORE").exists():
            return None  # HA is still restoring
        try:
            manifest = json.loads(manifest_file.read_text())
            backup_id = manifest["id"]
            entries = list(manifest["apps"])
        except (OSError, ValueError, KeyError, TypeError):
            _LOGGER.warning("Ignoring an unreadable %s", manifest_file)
            return None
        data = self.m.state.data
        if backup_id == data.get("ha_backup_pending") or self._lock.locked():
            return None  # our own backup in progress (or its cleanup was missed)
        if backup_id in data.get("ha_restored_ids", []):
            return None
        # Wait until every app file is complete (HA may still be writing them).
        missing = [e["file"] for e in entries if not _read_meta(self.ha_dir / e["file"])]
        age = time.time() - manifest_file.stat().st_mtime
        if missing and age < RESTORE_SETTLE_SECONDS:
            return None
        return await self.apply_ha_restore(backup_id, entries, missing)

    async def apply_ha_restore(self, backup_id: str, entries: list[dict], missing: list[str]) -> dict:
        _LOGGER.warning("A Home Assistant backup was restored; restoring its apps like HA OS does")
        result: dict[str, Any] = {"id": backup_id, "at": time.time(),
                                  "restored": [], "removed": [], "failed": [], "seen": False}
        in_backup = {e["slug"] for e in entries}
        # Safety net: snapshot every app we're about to change or remove.
        for slug in list(self.m.state.apps):
            try:
                await self.create(slug, prefix="before-restore_")
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Could not snapshot %s before restoring: %s", slug, err)
        for entry in entries:
            file = entry["file"]
            name = entry["slug"]
            if file in missing:
                result["failed"].append({"slug": name, "error": "missing from the backup"})
                continue
            try:
                info = await self.restore(file, [], trusted=True)
                result["restored"].append(info.get("name", name))
                (self.ha_dir / file).unlink(missing_ok=True)
            except Exception as err:  # noqa: BLE001 - keep going with the other apps
                _LOGGER.error("Could not restore %s: %s", name, err)
                result["failed"].append({"slug": name, "error": str(err)})
        for slug in [s for s in list(self.m.state.apps) if s not in in_backup]:
            try:
                rec_name = self.m.record(slug)["definition"]["config"].get("name", slug)
                await self.m.uninstall(slug, remove_data=True)
                result["removed"].append(rec_name)
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Could not remove %s: %s", slug, err)
                result["failed"].append({"slug": slug, "error": str(err)})
        if not result["failed"]:
            (self.ha_dir / MANIFEST).unlink(missing_ok=True)
        data = self.m.state.data
        data["ha_restored_ids"] = (data.get("ha_restored_ids", []) + [backup_id])[-20:]
        data["ha_restore"] = result
        self.m.state.save()
        _LOGGER.warning("Restored apps: %s; removed: %s; failed: %s",
                        result["restored"], result["removed"], result["failed"])
        return result

    def delete(self, name: str) -> None:
        self.path(name).unlink()

    # --- restore --------------------------------------------------------------------
    async def restore(self, name: str, approve: list[str], trusted: bool = False,
                      password: dict[str, Any] | None = None) -> dict[str, Any]:
        """Restore one app. trusted: from a restored Home Assistant backup, which the
        admin chose to restore, so the access approved back then is kept (like HA OS)."""
        file = self.path(name)
        meta = _read_meta(file)
        if not meta:
            raise AppError("This file isn't a AppDock backup")
        slug = meta["slug"]
        saved = meta["record"]
        d = saved["definition"]
        app = AppDefinition(d["repository"], d["repo_id"], self.m.settings.repos_dir, d["config"])

        async with self._lock:
            installed = slug in self.m.state.apps
            if not installed and not self.m.settings.allow_install:
                raise NewAppsBlocked  # restoring it would install it
            if not installed and trusted and self.m.install_password.enabled:
                raise InstallPasswordError(  # nobody to ask for it during an HA restore
                    "password_required", "Not installed: an install password is set. "
                    "Restore this app from its snapshot under Snapshots, with the password.")
            if trusted:
                if installed:
                    await self.m.stop(slug)
                granted = check_install(app.config, saved.get("granted", []))
                granted = list(dict.fromkeys(granted + [
                    p for p in saved.get("granted", []) if p.startswith("device:")]))
            elif not installed:
                # Restoring onto a fresh system: the user approves the access again.
                granted = check_install(app.config, approve)
                if missing := [p for p in saved.get("granted", []) if p.startswith("device:") and p not in approve]:
                    raise PolicyError("Approval required for: " + ", ".join(missing))
                granted = list(dict.fromkeys(granted + [p for p in saved.get("granted", []) if p in approve]))
                self.m.install_password.check(password)
            else:
                await self.m.stop(slug)
                granted = self.m.record(slug)["granted"]
                try:
                    check_install(app.config, granted)
                except PolicyError as err:
                    raise PolicyError(f"This backup's version asks for more access than you "
                                      f"approved. {err}") from err

            await asyncio.to_thread(
                _extract_tar, file, self.m.settings.apps_dir / slug,
                self.m.settings.addon_configs_dir / slug,
            )
            old = self.m.state.apps.get(slug, {})
            self.m.state.apps[slug] = {
                **saved,
                "granted": granted,
                "token": old.get("token") or secrets.token_hex(32),
                "ingress_token": old.get("ingress_token") or secrets.token_urlsafe(32),
            }
            self.m.state.save()
            await self.m._create_container(slug)  # noqa: SLF001 - same package
            # From an HA backup: leave the app running or stopped as it was back then.
            if not trusted or meta.get("running", True):
                await self.m.backend.start(container_name(app))
        _LOGGER.info("Restored %s from %s", slug, name)
        return await self.m.info(slug)


# --- tar helpers (run in a thread) ----------------------------------------------------
def _excluded(rel: str, patterns: list[str]) -> bool:
    rel = rel.lstrip("./")
    return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch("/" + rel, p) for p in patterns)


def _add_tree(tar: tarfile.TarFile, root: Path, arcroot: str, excludes: list[str]) -> None:
    if not root.is_dir():
        return
    tar.add(root, arcname=arcroot, recursive=False)
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if _excluded(rel, excludes) or any(_excluded(p.as_posix(), excludes) for p in Path(rel).parents if str(p) != "."):
            continue
        if path.is_socket() or path.is_fifo():
            continue
        tar.add(path, arcname=f"{arcroot}/{rel}", recursive=False)


def _write_tar(target: Path, meta: dict, data: Path, config: Path, excludes: list[str]) -> None:
    tmp = target.with_suffix(".partial")
    with tarfile.open(tmp, "w:gz") as tar:
        raw = json.dumps(meta, indent=2).encode()
        info = tarfile.TarInfo("backup.json")
        info.size, info.mtime = len(raw), int(meta["created"])
        tar.addfile(info, io.BytesIO(raw))
        _add_tree(tar, data, "data", excludes)
        _add_tree(tar, config, "config", [])
    tmp.replace(target)


def _read_meta(file: Path) -> dict | None:
    try:
        with tarfile.open(file, "r:gz") as tar:
            member = tar.getmember("backup.json")
            return json.loads(tar.extractfile(member).read())
    except (OSError, KeyError, tarfile.TarError, ValueError):
        return None


def _extract_tar(file: Path, data: Path, config: Path) -> None:
    for folder in (data, config):
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
    with tarfile.open(file, "r:gz") as tar:
        for member in tar.getmembers():
            top, _, rest = member.name.partition("/")
            if top not in ("data", "config") or not rest:
                continue
            member.name = rest
            # "data" filter: refuses absolute paths, links out of the folder, devices.
            tar.extract(member, data if top == "data" else config, filter="data")
