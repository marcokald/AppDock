"""The agent switches itself to another version of its published image.

Home Assistant asks for this when the AppDock integration has another version than the
agent, so both always match. A container can't replace itself while it runs, so the
agent starts a short-lived helper container from its own, current image
(python -m appdock_agent.self_update <agent container> <version>), which works for any
target version, older ones without this module included. The helper stops the agent,
points the agent's image name at the new version, creates the new agent with the same
name, folders, networks and settings, and puts the old agent and image name back if
the new one doesn't keep running. The new agent copies the helper's
log into its own and removes it.

Agents built from source (any image other than the published one) are never replaced.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from typing import Any

from aiodocker.exceptions import DockerError

_LOGGER = logging.getLogger(__name__)

PUBLISHED_IMAGE = "ghcr.io/marcokald/homeassistant-appdock-agent"
LABEL_HELPER = "io.appdock.agent-updater"
DOCKER_SOCKET = "/var/run/docker.sock"
START_DELAY = 2  # seconds: lets the agent answer Home Assistant before it stops
RUNNING_CHECK = 10  # seconds the new agent must keep running, else the old one returns
# Settings of the old container that are only copied when they differ from its image's
# defaults; otherwise the new image's own defaults apply.
IMAGE_DEFAULTS = ("Cmd", "Entrypoint", "WorkingDir", "User", "ExposedPorts", "Volumes",
                  "StopSignal", "Healthcheck")


class SelfUpdateError(Exception):
    """The agent can't switch to the requested version."""


def split_image(ref: str) -> tuple[str, str]:
    """("repository", "tag") of an image reference; the tag defaults to "latest"."""
    name = ref.split("@", 1)[0]
    repo, sep, tag = name.rpartition(":")
    if not sep or "/" in tag:  # no tag, or the colon belongs to a registry port
        return name, "latest"
    return repo, tag


def disabled() -> bool:
    return os.environ.get("AGENT_SELF_UPDATE", "").strip().lower() in ("0", "false", "no", "off")


async def own_container(docker) -> dict[str, Any]:
    own_id = os.environ.get("AGENT_CONTAINER", os.environ.get("HOSTNAME", ""))
    return await (await docker.containers.get(own_id)).show()


def _socket_source(info: dict[str, Any]) -> str | None:
    for mount in info.get("Mounts") or []:
        if mount.get("Destination") == DOCKER_SOCKET:
            return mount.get("Source")
    return None


def why_not(info: dict[str, Any]) -> str | None:
    """Why this agent can't replace itself, or None when it can."""
    if disabled():
        return "turned off with AGENT_SELF_UPDATE"
    repo, _ = split_image(info["Config"]["Image"])
    if repo != PUBLISHED_IMAGE:
        return f"the agent runs from {info['Config']['Image']}, not the published image"
    if not _socket_source(info):
        return f"the Docker socket isn't mounted at {DOCKER_SOCKET}"
    return None


async def status(docker) -> dict[str, Any]:
    if docker is None:
        return {"possible": False, "reason": "no connection to Docker"}
    try:
        reason = why_not(await own_container(docker))
    except DockerError as err:
        reason = f"the agent can't inspect its own container ({err.message})"
    return {"possible": reason is None, "reason": reason}


async def start(docker, version: str) -> None:
    """Get the image of version and start the helper that swaps the agent over."""
    if docker is None:
        raise SelfUpdateError("The agent can't update itself: no connection to Docker")
    info = await own_container(docker)
    reason = why_not(info)
    if reason:
        raise SelfUpdateError(f"The agent can't update itself: {reason}")
    repo, _ = split_image(info["Config"]["Image"])
    _LOGGER.info("Switching the agent to version %s", version)
    try:
        async for event in docker.images.pull(repo, tag=version, stream=True):
            if "error" in event:
                raise DockerError(500, {"message": event["error"]})
    except DockerError as err:
        raise SelfUpdateError(
            f"Version {version} of the agent couldn't be downloaded: {err.message}") from err
    name = info["Name"].lstrip("/")
    helper = f"{name}-updater"
    try:
        await (await docker.containers.get(helper)).delete(force=True)  # an old one
    except DockerError:
        pass
    container = await docker.containers.create({
        "Image": info["Image"],  # the running agent's image: it has this module
        "Cmd": ["python", "-m", "appdock_agent.self_update", info["Id"], version],
        "Labels": {LABEL_HELPER: "true"},
        "HostConfig": {"Binds": [f"{_socket_source(info)}:{DOCKER_SOCKET}"],
                       "NetworkMode": "none"},
    }, name=helper)
    await container.start()


async def collect_helpers(docker) -> None:
    """At startup: put the log of a finished helper in the agent's log, and remove it."""
    try:
        helpers = await docker.containers.list(
            all=True, filters={"label": [f"{LABEL_HELPER}=true"]})
    except DockerError:
        return
    for helper in helpers:
        info = await helper.show()
        if info["State"].get("Running"):
            continue  # still swapping (this is the old agent starting again): leave it
        for line in await helper.log(stdout=True, stderr=True):
            _LOGGER.info("Self-update: %s", line.rstrip())
        await helper.delete(force=True)


# --- the helper ---------------------------------------------------------------------------
def new_config(
    old: dict[str, Any], old_image: dict[str, Any], new_image: dict[str, Any],
) -> dict[str, Any]:
    """Create-settings of the replacement: the old container's settings, except the
    environment variables and labels that came from the old image and that the new
    image brings its own value for. The rest is kept, also when the old image had it:
    Docker Compose puts its labels (project, service) on images it builds, and without
    them on the container, Compose no longer recognises the agent as its own."""
    oc, ic = old["Config"], old_image.get("Config") or {}
    nc = new_image.get("Config") or {}
    old_env = set(ic.get("Env") or [])
    new_env_names = {e.split("=", 1)[0] for e in nc.get("Env") or []}
    old_labels, new_labels = ic.get("Labels") or {}, nc.get("Labels") or {}
    config: dict[str, Any] = {
        "Image": oc["Image"],
        "Env": [e for e in oc.get("Env") or []
                if not (e in old_env and e.split("=", 1)[0] in new_env_names)],
        "Labels": {k: v for k, v in (oc.get("Labels") or {}).items()
                   if not (old_labels.get(k) == v and k in new_labels)},
        "Tty": oc.get("Tty", False),
        "OpenStdin": oc.get("OpenStdin", False),
        "HostConfig": old["HostConfig"],
    }
    for key in IMAGE_DEFAULTS:
        if oc.get(key) != ic.get(key):
            config[key] = oc.get(key)
    primary = old["HostConfig"].get("NetworkMode")
    networks = old["NetworkSettings"].get("Networks") or {}
    if primary in networks:
        config["NetworkingConfig"] = {
            "EndpointsConfig": {primary: endpoint(old, networks[primary])}}
    return config


def endpoint(old: dict[str, Any], ep: dict[str, Any]) -> dict[str, Any]:
    """A network attachment like the old one: same fixed address and aliases."""
    own_names = {old["Id"], old["Id"][:12], old["Config"].get("Hostname")}
    result: dict[str, Any] = {
        "Aliases": [a for a in ep.get("Aliases") or [] if a not in own_names]}
    if ep.get("IPAMConfig"):
        result["IPAMConfig"] = ep["IPAMConfig"]
    return result


async def _wait_running(container, seconds: int) -> bool:
    """Whether the container keeps running. With a restart policy, Docker restarts a
    crashing agent at once, so restarts count as failures too."""
    for _ in range(seconds):
        await asyncio.sleep(1)
        info = await container.show()
        state = info["State"]
        if not state.get("Running") or state.get("Restarting") or info.get("RestartCount"):
            return False
    return True


async def replace(docker, old_id: str, version: str) -> None:
    """Swap the agent container for one from the new image."""
    await asyncio.sleep(START_DELAY)
    old_container = await docker.containers.get(old_id)
    old = await old_container.show()
    name = old["Name"].lstrip("/")
    repo, tag = split_image(old["Config"]["Image"])
    old_image = await docker.images.inspect(old["Image"])
    new_image = await docker.images.inspect(f"{repo}:{version}")
    config = new_config(old, old_image, new_image)
    primary = old["HostConfig"].get("NetworkMode")
    networks = old["NetworkSettings"].get("Networks") or {}

    print(f"Switching {name} to version {version}", flush=True)
    await old_container.stop(t=30)
    await old_container.rename(f"{name}-old")
    new = None
    try:
        # The container keeps its image name (for example :latest, as in the Compose
        # file), which now means the new version: "docker compose up" keeps it.
        if tag != version:
            await docker.images.tag(f"{repo}:{version}", repo, tag=tag)
        new = await docker.containers.create(config, name=name)
        for net, ep in networks.items():
            if net != primary:
                await (await docker.networks.get(net)).connect(
                    {"Container": new.id, "EndpointConfig": endpoint(old, ep)})
        await new.start()
        if not await _wait_running(new, RUNNING_CHECK):
            raise RuntimeError("the new agent stopped right after starting")
    except Exception as err:  # noqa: BLE001 - anything: put the old agent back
        print(f"Switching failed ({err}); starting the previous agent again", flush=True)
        if new is not None:
            try:
                await new.delete(force=True)
            except DockerError:
                pass
        if tag != version:
            await docker.images.tag(old["Image"], repo, tag=tag)  # the name back too
        await old_container.rename(name)
        await old_container.start()
        raise
    await old_container.delete(force=True)
    print(f"{name} now runs version {version}", flush=True)


async def _main(old_id: str, version: str) -> int:
    import aiodocker

    docker = aiodocker.Docker()
    try:
        await replace(docker, old_id, version)
        return 0
    except Exception:  # noqa: BLE001 - already reported
        return 1
    finally:
        await docker.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1], sys.argv[2])))
