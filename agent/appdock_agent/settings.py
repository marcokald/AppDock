"""Agent settings, read from environment variables."""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass, field
from pathlib import Path

_ARCH_MAP = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
    "armv7l": "armv7",
}


def detect_arch() -> str:
    machine = platform.machine().lower()
    return _ARCH_MAP.get(machine, machine)


@dataclass
class Settings:
    # Where the agent keeps its own state, app data and cloned repositories.
    data_dir: Path = Path(os.environ.get("AGENT_DATA_DIR", "/data"))
    # Unix socket that Home Assistant talks to (shared volume with the HA container).
    socket_path: Path = Path(os.environ.get("AGENT_SOCKET", "/run/appdock-agent/agent.sock"))
    # Port for the emulated Supervisor API on the app network (never published).
    supervisor_port: int = int(os.environ.get("SUPERVISOR_PORT", "80"))
    # Docker network apps are attached to. The agent joins it with alias "supervisor",
    # and creates it when it doesn't exist.
    app_network: str = os.environ.get("APP_NETWORK", "appdock")
    docker_url: str = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    arch: str = os.environ.get("AGENT_ARCH", detect_arch())
    # Apps get this time zone. Without TZ, the agent uses Home Assistant's.
    timezone: str = os.environ.get("TZ", "UTC")
    # Agent-side mount points of shared folders. Host paths are resolved at runtime.
    share_dir: Path = Path(os.environ.get("AGENT_SHARE_DIR", "/share"))
    media_dir: Path = Path(os.environ.get("AGENT_MEDIA_DIR", "/media"))
    ssl_dir: Path = Path(os.environ.get("AGENT_SSL_DIR", "/ssl"))
    backup_dir: Path = Path(os.environ.get("AGENT_BACKUP_DIR", "/backup"))
    ha_config_dir: Path = Path(os.environ.get("AGENT_HA_CONFIG_DIR", "/homeassistant"))
    # Optional: the host's sound server socket (PipeWire or PulseAudio), mounted here.
    audio_socket: Path = Path(os.environ.get("AGENT_AUDIO_SOCKET", "/run/audio/pulse.sock"))
    # How Home Assistant reaches app ports. HA normally runs with network_mode: host, so
    # it can't resolve app hostnames; discovery info is rewritten to this host and the
    # published port. Set to an empty string if HA is attached to the app network.
    ha_app_host: str = os.environ.get("HA_APP_HOST", "127.0.0.1")
    # ALLOW_INSTALL=false: no new apps, not even from a backup; installed apps can still
    # be updated, started, stopped and uninstalled. Set on the agent, so someone who
    # gets into Home Assistant can't change it.
    allow_install: bool = os.environ.get("ALLOW_INSTALL", "").strip().lower() \
        not in ("0", "false", "no", "off")
    # INSTALL_PASSWORD: new apps only with this password (see install_password.py). The
    # agent keeps only a key derived from it, and removes it from its environment.
    install_password: str = os.environ.get("INSTALL_PASSWORD", "")
    # Comma-separated list of allowed repository URL prefixes. Empty = any.
    allowed_repositories: list[str] = field(
        default_factory=lambda: [
            p.strip()
            for p in os.environ.get("ALLOWED_REPOSITORIES", "").split(",")
            if p.strip()
        ]
    )

    def socket_paths(self) -> list[Path]:
        """Where to serve the HA API.

        1. <HA config>/.appdock/agent.sock when HA's config folder is mounted
           (HA then finds it at /config/.appdock/agent.sock, no extra mount).
        2. AGENT_SOCKET (default /run/appdock-agent/agent.sock) when that folder is a
           shared volume, or when AGENT_SOCKET was set explicitly.
        """
        paths = []
        if self.ha_config_dir.is_dir():
            paths.append(self.ha_config_dir / ".appdock" / "agent.sock")
        if "AGENT_SOCKET" in os.environ or self.socket_path.parent.is_dir():
            paths.append(self.socket_path)
        return paths

    @property
    def audio_available(self) -> bool:
        return self.audio_socket.is_socket()

    @property
    def apps_dir(self) -> Path:
        return self.data_dir / "apps"

    @property
    def addon_configs_dir(self) -> Path:
        return self.data_dir / "addon_configs"

    @property
    def local_apps_dir(self) -> Path:
        """Put your own apps here (one folder per app, like an app repository)."""
        return self.data_dir / "local_apps"

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repositories"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"
