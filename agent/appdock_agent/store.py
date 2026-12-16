"""App repositories: cloning with git and parsing app definitions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .policy import requested_permissions

_LOGGER = logging.getLogger(__name__)

OFFICIAL_REPOSITORY = "https://github.com/home-assistant/addons"
COMMUNITY_REPOSITORY = "https://github.com/hassio-addons/repository"

# Apps whose binaries need CPU instructions older CPUs lack (they crash with SIGILL).
CPU_REQUIRES = {"piper": "avx", "whisper": "avx"}


def cpu_flags() -> set[str]:
    try:
        text = Path("/proc/cpuinfo").read_text()
    except OSError:
        return set()
    flags: set[str] = set()
    for line in text.splitlines():
        if line.startswith(("flags", "Features")):
            flags.update(line.split(":", 1)[1].split())
    return flags


_CPU_FLAGS: set[str] | None = None


def has_cpu_flag(flag: str) -> bool:
    global _CPU_FLAGS
    if _CPU_FLAGS is None:
        _CPU_FLAGS = cpu_flags()
    return not _CPU_FLAGS or flag in _CPU_FLAGS  # unknown CPU info: don't block
_CONFIG_NAMES = ("config.yaml", "config.yml", "config.json")


LOCAL_REPOSITORY = "local"


def repository_id(url: str) -> str:
    """Same scheme as the Supervisor: 'core' for the official repo, 'local' for your
    own apps, else a sha1 prefix of the URL."""
    if url.rstrip("/") == OFFICIAL_REPOSITORY:
        return "core"
    if url == LOCAL_REPOSITORY:
        return "local"
    return hashlib.sha1(url.lower().rstrip("/").encode()).hexdigest()[:8]


@dataclass
class AppDefinition:
    repository: str
    repo_id: str
    path: Path
    config: dict[str, Any]
    readme: str | None = None
    repo_name: str = ""
    translations: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def slug(self) -> str:
        return str(self.config["slug"])

    @property
    def full_slug(self) -> str:
        return f"{self.repo_id}_{self.slug}"

    @property
    def hostname(self) -> str:
        return f"{self.repo_id}-{self.slug}".replace("_", "-")

    @property
    def version(self) -> str:
        return str(self.config["version"])

    def image(self, arch: str) -> str | None:
        image = self.config.get("image")
        if not image:
            # Built locally from the app's Dockerfile (Supervisor uses the same idea).
            return f"local/{arch}-app-{self.slug}" if self.needs_build else None
        return image.replace("{arch}", arch)

    @property
    def needs_build(self) -> bool:
        return not self.config.get("image") and (self.path / "Dockerfile").is_file()

    def build_args(self, arch: str) -> dict[str, str]:
        """BUILD_FROM/BUILD_ARCH/... like the Supervisor passes to docker build."""
        args = {"BUILD_ARCH": arch, "BUILD_VERSION": self.version}
        for name in ("build.yaml", "build.yml", "build.json"):
            if (self.path / name).is_file():
                data = _load_translations(self.path / name)  # yaml/json dict loader
                if base := (data.get("build_from") or {}).get(arch):
                    args["BUILD_FROM"] = base
                args.update({k: str(v) for k, v in (data.get("args") or {}).items()})
                break
        return args

    @property
    def source(self) -> str:
        if self.repository == LOCAL_REPOSITORY:
            return "Local"
        if self.repository.rstrip("/") == OFFICIAL_REPOSITORY:
            return "Official"
        if self.repository.rstrip("/") == COMMUNITY_REPOSITORY:
            return "Community"
        return self.repo_name or self.repository.rstrip("/").rsplit("/", 1)[-1]

    def icon_path(self) -> Path | None:
        for name in ("icon.png", "logo.png"):
            if (self.path / name).is_file():
                return self.path / name
        return None

    def unsupported_reason(self, arch: str) -> str | None:
        if arch not in (self.config.get("arch") or []):
            return f"not available for {arch}"
        flag = CPU_REQUIRES.get(self.slug)
        if flag and not has_cpu_flag(flag):
            return f"your CPU lacks the {flag.upper()} instructions this app needs"
        if not self.config.get("image") and not self.needs_build:
            return "has no image and no Dockerfile"
        if self.config.get("docker_api"):
            return "requests Docker API access, which this agent never grants"
        return None

    def summary(self, arch: str) -> dict[str, Any]:
        reason = self.unsupported_reason(arch)
        return {
            "slug": self.full_slug,
            "name": self.config.get("name", self.slug),
            "description": self.config.get("description", ""),
            "version": self.version,
            "repository": self.repository,
            "url": self.config.get("url"),
            "installable": reason is None,
            "unsupported_reason": reason,
            "permissions": requested_permissions(self.config),
            "ingress": bool(self.config.get("ingress")),
            "source": self.source,
            "has_icon": self.icon_path() is not None,
        }


def _load_config(path: Path) -> dict[str, Any] | None:
    try:
        text = path.read_text()
        data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as err:
        _LOGGER.warning("Skipping %s: %s", path, err)
        return None
    if not isinstance(data, dict) or not {"slug", "version", "name"} <= data.keys():
        return None
    return data


def _load_translations(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text()
        data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def parse_repository(url: str, root: Path) -> list[AppDefinition]:
    """Find app definitions up to two levels below the repository root."""
    repo_id = repository_id(url)
    repo_name = ""
    for meta in ("repository.yaml", "repository.yml", "repository.json"):
        if (root / meta).is_file():
            data = _load_translations(root / meta)  # same loader: yaml/json dict
            repo_name = str(data.get("name") or "")
            break
    apps: list[AppDefinition] = []
    candidates = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    candidates += [c for p in list(candidates) for c in p.iterdir() if c.is_dir()]
    for folder in candidates:
        for name in _CONFIG_NAMES:
            cfg_path = folder / name
            if cfg_path.is_file():
                cfg = _load_config(cfg_path)
                if cfg:
                    readme = folder / "README.md"
                    translations = {}
                    for tname in ("en.yaml", "en.yml", "en.json"):
                        tpath = folder / "translations" / tname
                        if tpath.is_file():
                            translations = _load_translations(tpath)
                            break
                    apps.append(
                        AppDefinition(
                            repository=url,
                            repo_id=repo_id,
                            path=folder,
                            config=cfg,
                            readme=readme.read_text() if readme.is_file() else None,
                            repo_name=repo_name,
                            translations=translations,
                        )
                    )
                break
    return apps


class Store:
    def __init__(self, repos_dir: Path, arch: str) -> None:
        self.repos_dir = repos_dir
        self.arch = arch
        self.apps: dict[str, AppDefinition] = {}
        self._lock = asyncio.Lock()

    def _repo_dir(self, url: str) -> Path:
        return self.repos_dir / repository_id(url)

    async def _git(self, *args: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            "git", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(f"git {' '.join(args)} failed: {err.decode().strip()}")

    async def sync_repository(self, url: str) -> None:
        target = self._repo_dir(url)
        if (target / ".git").is_dir():
            await self._git("-C", str(target), "fetch", "--depth", "1", "origin")
            await self._git("-C", str(target), "reset", "--hard", "FETCH_HEAD")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            await self._git("clone", "--depth", "1", url, str(target))

    local_dir: Path | None = None  # your own apps, set by __main__

    async def reload(self, urls: list[str], fetch: bool = True) -> None:
        async with self._lock:
            apps: dict[str, AppDefinition] = {}
            if self.local_dir and self.local_dir.is_dir():
                for app in parse_repository(LOCAL_REPOSITORY, self.local_dir):
                    apps[app.full_slug] = app
            for url in urls:
                try:
                    if fetch or not self._repo_dir(url).is_dir():
                        try:
                            await self.sync_repository(url)
                        except RuntimeError as err:
                            if not self._repo_dir(url).is_dir():
                                raise
                            # Offline or GitHub down: keep serving the last good copy.
                            _LOGGER.warning("Using cached copy of %s: %s", url, err)
                    for app in parse_repository(url, self._repo_dir(url)):
                        apps[app.full_slug] = app
                except Exception as err:  # noqa: BLE001 - one bad repo must not break the rest
                    _LOGGER.error("Repository %s failed: %s", url, err)
            self.apps = apps
            _LOGGER.info("Store loaded: %d apps from %d repositories", len(apps), len(urls))
