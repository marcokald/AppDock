"""Translate an app definition into a Docker Engine API container spec.

Pure functions only (no Docker calls), so the result can be unit tested.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .policy import map_entries
from .store import AppDefinition

LABEL_MANAGED = "io.appdock.managed"
LABEL_SLUG = "io.appdock.slug"
# The agent's folder inside HA's config folder (socket, pairing code, HA backup files).
AGENT_DIR = ".appdock"
HIDDEN_TMPFS = "ro,size=4k,mode=0000"

# map type -> (agent-side folder key, mount target in the app container)
MAP_TARGETS = {
    "config": ("ha_config", "/config"),  # legacy name for the HA config folder
    "homeassistant_config": ("ha_config", "/homeassistant"),
    "app_config": ("addon_config", "/config"),
    "all_app_configs": ("all_addon_configs", "/app_configs"),
    # legacy names, deprecated by the Supervisor in 2026.07
    "addon_config": ("addon_config", "/config"),
    "all_addon_configs": ("all_addon_configs", "/addon_configs"),
    "ssl": ("ssl", "/ssl"),
    "share": ("share", "/share"),
    "media": ("media", "/media"),
    "backup": ("backup", "/backup"),
}


@dataclass
class MountContext:
    """Host-side paths (as the Docker daemon sees them) for folders an app may mount."""

    data: str  # this app's /data folder
    folders: dict[str, str | None] = field(default_factory=dict)


def container_name(app: AppDefinition) -> str:
    return f"app_{app.full_slug}"


def build_container_spec(
    app: AppDefinition,
    *,
    arch: str,
    network: str,
    token: str,
    timezone: str,
    mounts: MountContext,
    granted: list[str],
    ports: dict[str, int | None] | None = None,
    devices: list[str] | None = None,
    supervisor_ip: str | None = None,
    ipv6: bool = True,
) -> dict[str, Any]:
    cfg = app.config
    granted_set = set(granted)
    image = app.image(arch)
    if not image:
        raise ValueError(f"{app.full_slug} has no prebuilt image")

    env = [
        f"SUPERVISOR_TOKEN={token}",
        f"HASSIO_TOKEN={token}",  # legacy name, still read by older images
        f"TZ={timezone}",
    ]
    for key, value in (cfg.get("environment") or {}).items():
        env.append(f"{key}={value}")

    binds = [f"{mounts.data}:/data:rw"]
    hidden: list[str] = []
    for entry in map_entries(cfg):
        target = MAP_TARGETS.get(entry["type"])
        if not target:
            continue
        source = mounts.folders.get(target[0])
        if not source:
            continue  # folder not provided to the agent; skip instead of failing
        dest = entry["path"] or target[1]
        binds.append(f"{source}:{dest}:{'ro' if entry['read_only'] else 'rw'}")
        if target[0] == "ha_config":
            hidden.append(f"{dest.rstrip('/')}/{AGENT_DIR}")

    # Sound: share the host's PulseAudio/PipeWire socket the way HAOS shares its
    # audio service (same paths), when the user gave the agent one.
    if cfg.get("audio") and "audio" in granted_set and mounts.folders.get("audio_socket"):
        binds += [
            f"{mounts.folders['audio_socket']}:/run/audio/pulse.sock:rw",
            f"{mounts.folders['pulse_client']}:/etc/pulse/client.conf:ro",
            f"{mounts.folders['asound']}:/etc/asound.conf:ro",
        ]

    host_network = bool(cfg.get("host_network")) and "host_network" in granted_set
    exposed: dict[str, dict] = {}
    port_bindings: dict[str, list[dict[str, str]]] = {}
    effective_ports = dict(cfg.get("ports") or {})
    effective_ports.update(ports or {})
    if not host_network:
        announces = bool(cfg.get("discovery"))
        for container_port, host_port in effective_ports.items():
            key = container_port if "/" in str(container_port) else f"{container_port}/tcp"
            exposed[key] = {}
            if host_port:
                port_bindings[key] = [{"HostPort": str(host_port)}]
            elif announces and key.endswith("/tcp"):
                # HA runs on the host network and can't reach app hostnames. Apps
                # that announce a service to HA (Piper, Whisper, ...) get their
                # closed ports published on localhost only, on a free port.
                port_bindings[key] = [{"HostIp": "127.0.0.1", "HostPort": ""}]

    dev_list = []
    for dev in list(cfg.get("devices") or []) + list(devices or []):
        host_dev = dev.split(":")[0]
        if f"device:{host_dev}" in granted_set or dev in (devices or []):
            dev_list.append(
                {"PathOnHost": host_dev, "PathInContainer": host_dev, "CgroupPermissions": "rwm"}
            )

    cap_add = [c for c in (cfg.get("privileged") or []) if f"privileged:{c}" in granted_set]

    host_config: dict[str, Any] = {
        "Binds": binds,
        "PortBindings": port_bindings,
        "NetworkMode": "host" if host_network else network,
        "Privileged": bool(cfg.get("full_access")) and "full_access" in granted_set,
        "CapAdd": cap_add,
        "Devices": dev_list,
        "Init": bool(cfg.get("init", True)),
        # No Docker restart policy: Docker would restart the *same* container, and
        # many apps can't start twice on the same filesystem (Tailscale's start
        # script fails). The agent's watchdog starts a fresh one instead, like the
        # Supervisor does.
        "RestartPolicy": {"Name": "no"},
        "Tmpfs": {
            **({"/tmp": ""} if cfg.get("tmpfs") else {}),
            # Apps with access to HA's config folder must not see the agent's socket
            # and pairing code in it: that would let them control Docker. An empty,
            # read-only layer covers that folder.
            **{path: HIDDEN_TMPFS for path in hidden},
        },
        "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "3"}},
    }
    security_opt = []
    if cfg.get("apparmor") is False and "apparmor_disabled" in granted_set:
        security_opt.append("apparmor=unconfined")
    elif "privileged:SYS_ADMIN" in granted_set:
        # Apps that need SYS_ADMIN (e.g. Tailscale mounts in its own namespace) ship
        # an AppArmor profile that allows it; HAOS loads it. Docker can't load app
        # profiles, and its default profile blocks mount even with SYS_ADMIN, so run
        # these without AppArmor. SYS_ADMIN itself already had to be approved.
        security_opt.append("apparmor=unconfined")
    if security_opt:
        host_config["SecurityOpt"] = security_opt
    if cfg.get("host_dbus") and "host_dbus" in granted_set:
        host_config["Binds"].append("/run/dbus:/run/dbus:ro")  # same as the Supervisor
    if cfg.get("host_pid") and "host_pid" in granted_set:
        host_config["PidMode"] = "host"
    if cfg.get("host_ipc") and "host_ipc" in granted_set:
        host_config["IpcMode"] = "host"
    if cfg.get("host_uts") and "host_uts" in granted_set:
        host_config["UTSMode"] = "host"
    if not host_network and ipv6:
        # Docker turns IPv6 off inside containers on networks without IPv6, but apps
        # are written for HAOS, where it's on: many web servers listen on [::] and
        # crash without it (e.g. VLC's nginx). Turn it back on for this container.
        host_config["Sysctls"] = {"net.ipv6.conf.all.disable_ipv6": "0"}
    if host_network and supervisor_ip:
        # Apps on the host network can't resolve the "supervisor" alias. The host can
        # route to bridge IPs directly, so point the name at the agent's bridge address.
        host_config["ExtraHosts"] = [f"supervisor:{supervisor_ip}"]

    spec: dict[str, Any] = {
        "Image": f"{image}:{app.version}",
        "Hostname": app.hostname,
        "Env": env,
        "Labels": {LABEL_MANAGED: "true", LABEL_SLUG: app.full_slug},
        "ExposedPorts": exposed,
        "HostConfig": host_config,
    }
    if cfg.get("stdin"):
        spec["OpenStdin"] = True
    if not host_network:
        spec["NetworkingConfig"] = {
            "EndpointsConfig": {network: {"Aliases": [app.hostname]}}
        }
    return spec
