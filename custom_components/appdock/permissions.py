"""Plain-language descriptions of the access an app asks for."""

from __future__ import annotations

# Plain-language explanations of permissions, shown before the user approves them.
PERMISSION_TEXT = {
    "full_access": "Full access to your computer (privileged mode). The app can do anything.",
    "host_network": "Use your computer's network directly instead of its own isolated network",
    "host_pid": "See all processes running on your computer",
    "host_ipc": "Share memory with processes on your computer",
    "host_uts": "Change your computer's hostname",
    "host_dbus": "Talk to system services on your computer (D-Bus)",
    "uart": "Access serial ports (USB sticks such as Zigbee or Z-Wave)",
    "usb": "Access USB devices",
    "gpio": "Access GPIO pins",
    "video": "Access video devices (cameras, GPUs)",
    "audio": "Play and record sound",
    "udev": "Read hardware events from your computer",
    "kernel_modules": "Load kernel modules on your computer",
    "apparmor_disabled": "Run without AppArmor protection",
}
_MAP_TEXT = {
    "homeassistant_config": "your Home Assistant configuration folder",
    "config": "your Home Assistant configuration folder",
    "all_app_configs": "the configuration folders of all apps",
    "all_addon_configs": "the configuration folders of all apps",
    "backup": "your backups",
    "ssl": "your SSL certificates",
    "share": "the shared folder",
    "media": "the media folder",
}


def describe_permission(perm: str) -> str:
    if perm in PERMISSION_TEXT:
        return PERMISSION_TEXT[perm]
    kind, _, rest = perm.partition(":")
    if kind == "privileged":
        return f"Extra system privilege: {rest}"
    if kind == "device":
        return f"Access the device {rest}"
    if kind == "map":
        folder, _, mode = rest.rpartition(":")
        what = "Read and change" if mode == "rw" else "Read"
        return f"{what} {_MAP_TEXT.get(folder, folder)}"
    if kind == "hassio_role":
        return f"Manage other apps ({rest} role)"
    return perm
