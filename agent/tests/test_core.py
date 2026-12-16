from __future__ import annotations

import json

import pytest

from appdock_agent.container import MountContext, build_container_spec
from appdock_agent.manager import AppError
from appdock_agent.options import OptionsError, device_values, validate
from appdock_agent.policy import PolicyError, check_install, requested_permissions
from appdock_agent.store import repository_id

from .conftest import MOSQUITTO, ZIGBEE

REPO_ID = repository_id("https://github.com/example/apps")
MOSQ_SLUG = f"{REPO_ID}_mosquitto"


# --- options -----------------------------------------------------------------
def test_options_valid():
    schema = {"port": "port", "level": "list(debug|info)", "name": "str?",
              "n": "int(1,5)", "users": [{"u": "str"}], "ratio": "float(0,1)"}
    out = validate(schema, {"port": "1883", "level": "info", "n": 3,
                            "users": [{"u": "a"}], "ratio": 0.5})
    assert out == {"port": 1883, "level": "info", "n": 3, "users": [{"u": "a"}], "ratio": 0.5}


@pytest.mark.parametrize("options,msg", [
    ({"n": 9}, "out of range"),
    ({}, "required"),
    ({"n": None}, "required"),
    ({"n": True}, "integer"),
])
def test_options_invalid(options, msg):
    with pytest.raises(OptionsError, match=msg):
        validate({"n": "int(1,5)"}, options)


def test_options_supervisor_compatible_coercion():
    schema = {"flag": "bool", "port": "match(^(443|8443)$)", "tags": ["str?"]}
    out = validate(schema, {"flag": "false", "port": 443, "unknown": 1})
    assert out == {"flag": False, "port": "443"}


def test_options_schema_false_accepts_anything():
    assert validate(False, {"x": 1}) == {"x": 1}


# --- policy ------------------------------------------------------------------
def test_mosquitto_needs_no_approval():
    assert requested_permissions(MOSQUITTO) == []
    assert check_install(MOSQUITTO, []) == []


def test_zigbee_permissions():
    perms = requested_permissions(ZIGBEE)
    assert perms == ["privileged:NET_ADMIN", "uart", "map:homeassistant_config:rw"]
    with pytest.raises(PolicyError, match="Approval required"):
        check_install(ZIGBEE, ["uart"])
    assert check_install(ZIGBEE, perms) == perms


def test_docker_api_always_refused():
    with pytest.raises(PolicyError, match="never grants"):
        check_install({"docker_api": True}, ["docker_api"])


# --- container spec ------------------------------------------------------------
def test_container_spec(manager):
    app = manager.store.apps[f"{REPO_ID}_mosquitto"]
    spec = build_container_spec(
        app, arch="amd64", network="appdock", token="t0k", timezone="Europe/Amsterdam",
        mounts=MountContext(data="/h/data", folders={"ssl": "/h/ssl", "share": "/h/share"}),
        granted=[],
    )
    assert spec["Image"] == "homeassistant/amd64-addon-mosquitto:6.5.0"
    assert "SUPERVISOR_TOKEN=t0k" in spec["Env"]
    hc = spec["HostConfig"]
    assert hc["Binds"] == ["/h/data:/data:rw", "/h/ssl:/ssl:ro", "/h/share:/share:rw"]
    assert hc["PortBindings"]["1883/tcp"] == [{"HostPort": "1883"}]
    assert hc["Privileged"] is False and hc["NetworkMode"] == "appdock"
    assert spec["NetworkingConfig"]["EndpointsConfig"]["appdock"]["Aliases"] == [
        f"{REPO_ID}-mosquitto"
    ]


def test_ungranted_capabilities_are_dropped(manager):
    app = manager.store.apps[f"{REPO_ID}_zigbee2mqtt"]
    spec = build_container_spec(
        app, arch="amd64", network="n", token="t", timezone="UTC",
        mounts=MountContext(data="/d", folders={"ha_config": "/h/ha"}), granted=[],
    )
    assert spec["HostConfig"]["CapAdd"] == []


def test_agent_folder_is_hidden_from_apps_with_ha_config(manager):
    """Apps with access to HA's config folder must not see the agent's socket and
    pairing code: that would let them control Docker."""
    from appdock_agent.container import HIDDEN_TMPFS
    app = manager.store.apps[f"{REPO_ID}_zigbee2mqtt"]
    app.config["map"] = ["homeassistant_config:rw", "config:ro", "share:rw"]
    spec = build_container_spec(
        app, arch="amd64", network="n", token="t", timezone="UTC",
        mounts=MountContext(data="/d", folders={"ha_config": "/h/ha", "share": "/h/share"}),
        granted=[],
    )
    hc = spec["HostConfig"]
    assert "/h/ha:/homeassistant:rw" in hc["Binds"] and "/h/ha:/config:ro" in hc["Binds"]
    assert hc["Tmpfs"] == {"/homeassistant/.appdock": HIDDEN_TMPFS,
                           "/config/.appdock": HIDDEN_TMPFS}
    assert "ro" in HIDDEN_TMPFS.split(",")


# --- manager -----------------------------------------------------------------
async def test_install_lifecycle(manager):
    slug = f"{REPO_ID}_mosquitto"
    info = await manager.install(slug, approved=[], options={"debug": True})
    assert info["state"] == "started"
    assert info["options"]["debug"] is True
    options_file = manager.settings.apps_dir / slug / "options.json"
    assert json.loads(options_file.read_text())["debug"] is True
    assert manager.backend.pulled == ["homeassistant/amd64-addon-mosquitto:6.5.0"]

    with pytest.raises(AppError, match="already installed"):
        await manager.install(slug, approved=[])

    await manager.stop(slug)
    assert (await manager.info(slug))["state"] == "stopped"

    await manager.uninstall(slug, remove_data=True)
    assert slug not in manager.state.apps
    assert not options_file.exists()


async def test_install_requires_approval(manager):
    slug = f"{REPO_ID}_zigbee2mqtt"
    with pytest.raises(PolicyError):
        await manager.install(slug, approved=[])
    assert slug not in manager.state.apps
    info = await manager.install(slug, approved=requested_permissions(ZIGBEE))
    assert "uart" in info["granted"]


async def test_update_refuses_new_permissions(manager):
    slug = f"{REPO_ID}_mosquitto"
    await manager.install(slug, approved=[])
    newer = manager.store.apps[slug]
    newer.config = {**newer.config, "version": "7.0.0", "host_network": True}
    with pytest.raises(PolicyError, match="more access"):
        await manager.update(slug)
    newer.config.pop("host_network")
    info = await manager.update(slug)
    assert info["version"] == "7.0.0"


def test_device_values():
    schema = {"device": "device(subsystem=tty)", "net": {"dev": "device?"}, "name": "str"}
    opts = {"device": "/dev/ttyUSB0", "net": {"dev": "/dev/ttyACM0"}, "name": "/dev/fake"}
    assert device_values(schema, opts) == ["/dev/ttyUSB0", "/dev/ttyACM0"]


async def test_device_option_is_passed_to_container(manager):
    slug = f"{REPO_ID}_zigbee2mqtt"
    app = manager.store.apps[slug]
    app.config = {**app.config, "schema": {"serial": "device(subsystem=tty)"},
                  "options": {"serial": "/dev/ttyUSB0"}}
    await manager.install(slug, approved=requested_permissions(app.config))
    spec = manager.backend.containers[f"app_{slug}"]
    assert [d["PathOnHost"] for d in spec["HostConfig"]["Devices"]] == ["/dev/ttyUSB0"]
    await manager.set_options(slug, {"serial": "/dev/ttyACM0"})
    spec = manager.backend.containers[f"app_{slug}"]
    assert [d["PathOnHost"] for d in spec["HostConfig"]["Devices"]] == ["/dev/ttyACM0"]


async def test_serial_port_in_text_option_is_passed_when_uart_approved(manager):
    """Zigbee2MQTT keeps its port in serial.port (a plain string)."""
    slug = f"{REPO_ID}_zigbee2mqtt"
    app = manager.store.apps[slug]
    app.config = {**app.config, "schema": {"serial": {"port": "str?"}}, "options": {"serial": {}}}
    await manager.install(slug, approved=requested_permissions(app.config),
                          options={"serial": {"port": "/dev/serial/by-id/usb-ITead_Sonoff-if00"}})
    spec = manager.backend.containers[f"app_{slug}"]
    assert [d["PathOnHost"] for d in spec["HostConfig"]["Devices"]] == [
        "/dev/serial/by-id/usb-ITead_Sonoff-if00"]


async def test_text_dev_path_ignored_without_hardware_approval(manager):
    slug = f"{REPO_ID}_mosquitto"
    app = manager.store.apps[slug]
    app.config = {**app.config, "schema": {**app.config["schema"], "note": "str?"}}
    await manager.install(slug, approved=[], options={"note": "/dev/sda"})
    assert manager.backend.containers[f"app_{slug}"]["HostConfig"]["Devices"] == []


def test_ipv6_and_audio(manager, tmp_path):
    import socket

    app = manager.store.apps[f"{REPO_ID}_mosquitto"]
    app.config = {**app.config, "audio": True}
    kwargs = dict(arch="amd64", network="n", token="t", timezone="UTC")
    spec = build_container_spec(app, mounts=MountContext(data="/d"), granted=["audio"], **kwargs)
    assert spec["HostConfig"]["Sysctls"] == {"net.ipv6.conf.all.disable_ipv6": "0"}
    assert not any("pulse" in b for b in spec["HostConfig"]["Binds"])
    spec = build_container_spec(app, mounts=MountContext(data="/d"), granted=[], ipv6=False, **kwargs)
    assert "Sysctls" not in spec["HostConfig"]

    folders = {"audio_socket": "/run/user/1000/pulse/native", "pulse_client": "/a/client.conf",
               "asound": "/a/asound.conf"}
    spec = build_container_spec(app, mounts=MountContext(data="/d", folders=folders),
                                granted=["audio"], **kwargs)
    assert "/run/user/1000/pulse/native:/run/audio/pulse.sock:rw" in spec["HostConfig"]["Binds"]
    assert "/a/client.conf:/etc/pulse/client.conf:ro" in spec["HostConfig"]["Binds"]

    # Warning shown in the wizard when no sound server is shared.
    assert manager.warnings({"audio": True}) and not manager.warnings({})
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(tmp_path / "pulse.sock"))
    manager.settings.audio_socket = tmp_path / "pulse.sock"
    assert manager.warnings({"audio": True}) == []


async def test_start_uses_a_fresh_container(manager):
    """Like the Supervisor: no stale /tmp (bashio cache) after a restart or new options."""
    await manager.install(MOSQ_SLUG, approved=[])
    first = manager.backend.containers[f"app_{MOSQ_SLUG}"]
    await manager.restart(MOSQ_SLUG)
    assert manager.backend.containers[f"app_{MOSQ_SLUG}"] is not first
    assert manager.backend.pulled.count("homeassistant/amd64-addon-mosquitto:6.5.0") == 1


async def test_change_ports_after_install(manager):
    from appdock_agent.manager import AppError

    await manager.install(MOSQ_SLUG, approved=[])
    out = await manager.set_ports(MOSQ_SLUG, {"1883/tcp": 11883, "1884/tcp": None})
    assert out["1883/tcp"] == 11883 and out["1884/tcp"] is None
    hc = manager.backend.containers[f"app_{MOSQ_SLUG}"]["HostConfig"]
    assert hc["PortBindings"]["1883/tcp"] == [{"HostPort": "11883"}]
    # Closed for the network; this app announces itself to HA, so localhost only.
    assert hc["PortBindings"]["1884/tcp"] == [{"HostIp": "127.0.0.1", "HostPort": ""}]
    with pytest.raises(AppError):
        await manager.set_ports(MOSQ_SLUG, {"9999/tcp": 1})
    with pytest.raises(AppError):
        await manager.set_ports(MOSQ_SLUG, {"1883/tcp": 70000})


def test_tailscale_like_container(manager):
    """host_dbus, SYS_ADMIN (AppArmor) and no Docker restart policy."""
    app = manager.store.apps[MOSQ_SLUG]
    app.config = {**app.config, "host_dbus": True, "privileged": ["NET_ADMIN", "SYS_ADMIN"]}
    spec = build_container_spec(
        app, arch="amd64", network="n", token="t", timezone="UTC", mounts=MountContext(data="/d"),
        granted=["host_dbus", "privileged:NET_ADMIN", "privileged:SYS_ADMIN"])
    hc = spec["HostConfig"]
    assert "/run/dbus:/run/dbus:ro" in hc["Binds"]
    assert hc["SecurityOpt"] == ["apparmor=unconfined"]
    assert hc["RestartPolicy"] == {"Name": "no"}
    plain = build_container_spec(
        app, arch="amd64", network="n", token="t", timezone="UTC", mounts=MountContext(data="/d"),
        granted=[])
    assert "SecurityOpt" not in plain["HostConfig"]
    assert "/run/dbus:/run/dbus:ro" not in plain["HostConfig"]["Binds"]


async def test_watchdog_and_start_on_boot(manager):
    await manager.install(MOSQ_SLUG, approved=[])
    name = f"app_{MOSQ_SLUG}"
    # Crash: the watchdog restarts it on a fresh container.
    manager.backend.running.discard(name)
    first = manager.backend.containers[name]
    assert await manager.watchdog() == [MOSQ_SLUG]
    assert name in manager.backend.running and manager.backend.containers[name] is not first
    # Stopped by the user: left alone.
    await manager.user_stop(MOSQ_SLUG)
    assert await manager.watchdog() == []
    # Watchdog off: left alone too.
    await manager.user_start(MOSQ_SLUG)
    manager.set_app_options(MOSQ_SLUG, watchdog=False)
    manager.backend.running.discard(name)
    assert await manager.watchdog() == []
    # Crash loop: gives up after 5 restarts in 10 minutes.
    manager.set_app_options(MOSQ_SLUG, watchdog=True)
    for _ in range(5):
        manager.backend.running.discard(name)
        await manager.watchdog()
    manager.backend.running.discard(name)
    assert await manager.watchdog() == []
    # Start on boot (agent start / reboot), only for boot=auto.
    manager.backend.running.discard(name)
    manager.set_app_options(MOSQ_SLUG, boot="manual")
    await manager.boot()
    assert name not in manager.backend.running
    manager.set_app_options(MOSQ_SLUG, boot="auto")
    await manager.boot()
    assert name in manager.backend.running
    info = await manager.info(MOSQ_SLUG)
    assert (info["boot"], info["watchdog"], info["ingress_panel"]) == ("auto", True, True)
