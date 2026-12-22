"""Permission policy: which app capabilities need explicit user approval.

Every capability that widens what a container can reach on the host is listed as a
permission string. Installing an app requires the caller to approve every permission
the app requests. Some capabilities are refused outright because they would hand the
app control over Docker (and so root on the host).
"""

from __future__ import annotations

from typing import Any

# Map entries that only expose app-specific or media folders.
_BENIGN_MAPS = {"share", "media", "addon_config", "app_config", "ssl"}

# Capabilities we refuse regardless of approval.
REFUSED = {"docker_api"}


class PolicyError(PermissionError):
    pass


def map_entries(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise `map` into [{type, read_only, path}] (legacy strings and new dicts)."""
    result = []
    for entry in cfg.get("map", []) or []:
        if isinstance(entry, str):
            typ, _, mode = entry.partition(":")
            result.append({"type": typ, "read_only": mode != "rw", "path": None})
        elif isinstance(entry, dict):
            result.append(
                {
                    "type": entry["type"],
                    "read_only": entry.get("read_only", True),
                    "path": entry.get("path"),
                }
            )
    return result


def requested_permissions(cfg: dict[str, Any]) -> list[str]:
    perms: list[str] = []
    if cfg.get("docker_api"):
        perms.append("docker_api")
    if cfg.get("full_access"):
        perms.append("full_access")
    for flag in ("host_network", "host_pid", "host_ipc", "host_uts", "host_dbus"):
        if cfg.get(flag):
            perms.append(flag)
    for cap in cfg.get("privileged", []) or []:
        perms.append(f"privileged:{cap}")
    for dev in cfg.get("devices", []) or []:
        perms.append(f"device:{dev.split(':')[0]}")
    for flag in ("uart", "usb", "gpio", "video", "audio", "udev", "kernel_modules"):
        if cfg.get(flag):
            perms.append(flag)
    if cfg.get("apparmor") is False:
        perms.append("apparmor_disabled")
    if cfg.get("hassio_api") and cfg.get("hassio_role", "default") in ("manager", "admin"):
        perms.append(f"hassio_role:{cfg['hassio_role']}")
    for entry in map_entries(cfg):
        if entry["type"] in _BENIGN_MAPS and (entry["read_only"] or entry["type"] != "ssl"):
            continue
        mode = "ro" if entry["read_only"] else "rw"
        perms.append(f"map:{entry['type']}:{mode}")
    return perms


class NewAppsBlocked(PolicyError):
    """ALLOW_INSTALL=false: not a matter of approving access, so no approval helps."""

    def __init__(self) -> None:
        super().__init__("Installing new apps is turned off on this AppDock agent "
                         "(ALLOW_INSTALL=false). Installed apps can still be updated.")


def check_install(cfg: dict[str, Any], approved: list[str]) -> list[str]:
    """Raise PolicyError unless every requested permission is approved.

    Returns the list of granted permissions.
    """
    requested = requested_permissions(cfg)
    refused = [p for p in requested if p in REFUSED]
    if refused:
        raise PolicyError(
            f"App requests capabilities this agent never grants: {', '.join(refused)}"
        )
    missing = [p for p in requested if p not in set(approved)]
    if missing:
        raise PolicyError("Approval required for: " + ", ".join(missing))
    return requested
