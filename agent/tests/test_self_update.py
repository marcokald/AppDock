"""The agent switches itself to Home Assistant's version, through a helper container."""

from __future__ import annotations

import pytest
from aiodocker.exceptions import DockerError

from appdock_agent import self_update
from appdock_agent.self_update import (
    PUBLISHED_IMAGE, SelfUpdateError, new_config, split_image, why_not,
)

IMAGE_ENV = ["PATH=/usr/local/bin:/usr/bin", "PYTHONUNBUFFERED=1"]
IMAGE_LABELS = {"org.opencontainers.image.title": "AppDock agent"}


def agent_info(image=f"{PUBLISHED_IMAGE}:latest", mounts=None):
    """docker inspect of an agent started by Compose, on two networks."""
    return {
        "Id": "abc123def456789",
        "Name": "/homeassistant-appdock-agent",
        "Image": "sha256:old",
        "Config": {
            "Image": image, "Hostname": "abc123def456",
            "Env": IMAGE_ENV + ["TZ=Europe/Amsterdam"],
            "Labels": {**IMAGE_LABELS, "com.docker.compose.service": "homeassistant-appdock-agent",
                       "com.docker.compose.config-hash": "h1"},
            "Cmd": ["python", "-m", "appdock_agent"],
            "Entrypoint": ["/sbin/tini", "--"],
            "WorkingDir": "/opt/agent",
        },
        "HostConfig": {"NetworkMode": "agent_default",
                       "RestartPolicy": {"Name": "unless-stopped"},
                       "Binds": ["/var/run/docker.sock:/var/run/docker.sock"]},
        "Mounts": mounts if mounts is not None else [
            {"Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"},
            {"Source": "/srv/ha/config", "Destination": "/homeassistant"}],
        "NetworkSettings": {"Networks": {
            "agent_default": {"Aliases": ["homeassistant-appdock-agent", "abc123def456"]},
            "appdock": {"Aliases": ["supervisor"],
                        "IPAMConfig": {"IPv4Address": "172.30.32.2"}},
        }},
        "State": {"Running": True},
    }


OLD_IMAGE = {"Config": {"Env": IMAGE_ENV, "Labels": IMAGE_LABELS,
                        "Cmd": ["python", "-m", "appdock_agent"],
                        "Entrypoint": ["/sbin/tini", "--"], "WorkingDir": "/opt/agent"}}
NEW_IMAGE = {"Config": {"Env": ["PATH=/usr/local/bin:/usr/bin", "PYTHONUNBUFFERED=1"],
                        "Labels": {"org.opencontainers.image.title": "AppDock agent 2"},
                        "Cmd": ["python", "-m", "appdock_agent"],
                        "Entrypoint": ["/sbin/tini", "--"], "WorkingDir": "/opt/agent"}}


class FakeContainer:
    def __init__(self, docker, cid, info):
        self.docker, self.id, self.info = docker, cid, info

    async def show(self):
        return self.info

    async def start(self):
        self.docker.log.append(("start", self.info["Name"]))
        self.info["State"] = {"Running": not self.docker.new_agent_crashes
                              or self.info["Name"].endswith("-updater")
                              or self is self.docker.old}

    async def stop(self, t=10):
        self.docker.log.append(("stop", self.info["Name"]))
        self.info["State"] = {"Running": False}

    async def rename(self, name):
        self.docker.log.append(("rename", self.info["Name"], name))
        self.info["Name"] = "/" + name

    async def delete(self, force=False):
        self.docker.log.append(("delete", self.info["Name"]))
        self.docker.containers.items.pop(self.id, None)

    async def log(self, stdout=True, stderr=True):
        return ["Switching x to version 0.2.0\n", "x now runs version 0.2.0\n"]


class FakeContainers:
    def __init__(self, docker):
        self.docker, self.items = docker, {}

    async def get(self, ref):
        for c in self.items.values():
            if ref in (c.id, c.info["Name"].lstrip("/")):
                return c
        raise DockerError(404, {"message": f"No such container: {ref}"})

    async def create(self, config, name):
        self.docker.log.append(("create", name))
        cid = f"id-{name}"
        c = FakeContainer(self.docker, cid, {"Id": cid, "Name": "/" + name, "Config": config,
                                             "State": {"Running": False}})
        self.items[cid] = c
        self.docker.created[name] = config
        return c

    async def list(self, all=False, filters=None):
        return [c for c in self.items.values()
                if (c.info["Config"].get("Labels") or {}).get(self_update.LABEL_HELPER)]


class FakeImages:
    def __init__(self, docker):
        self.docker, self.published = docker, {"0.2.0", "0.1.1"}

    async def pull(self, repo, tag, stream=True):
        if tag not in self.published:
            raise DockerError(404, {"message": f"manifest for {repo}:{tag} not found"})
        self.docker.log.append(("pull", f"{repo}:{tag}"))
        yield {"status": "done"}

    async def tag(self, name, repo, tag=None):
        self.docker.log.append(("tag", name, f"{repo}:{tag}"))

    async def inspect(self, ref):
        return NEW_IMAGE if ref.endswith(":0.2.0") else OLD_IMAGE


class FakeNetwork:
    def __init__(self, docker, name):
        self.docker, self.name = docker, name

    async def connect(self, config):
        self.docker.log.append(("connect", self.name, config["EndpointConfig"]))


class FakeNetworks:
    def __init__(self, docker):
        self.docker = docker

    async def get(self, name):
        return FakeNetwork(self.docker, name)


class FakeDocker:
    def __init__(self, info):
        self.log, self.created, self.new_agent_crashes = [], {}, False
        self.containers = FakeContainers(self)
        self.images = FakeImages(self)
        self.networks = FakeNetworks(self)
        self.old = FakeContainer(self, info["Id"], info)
        self.containers.items[info["Id"]] = self.old


@pytest.fixture
def docker(monkeypatch):
    monkeypatch.setenv("HOSTNAME", "abc123def456789")
    monkeypatch.delenv("AGENT_SELF_UPDATE", raising=False)
    monkeypatch.setattr(self_update, "START_DELAY", 0)
    monkeypatch.setattr(self_update, "RUNNING_CHECK", 1)

    async def no_sleep(_):
        return None

    monkeypatch.setattr(self_update.asyncio, "sleep", no_sleep)
    return FakeDocker(agent_info())


def test_split_image():
    assert split_image("ghcr.io/x/agent:latest") == ("ghcr.io/x/agent", "latest")
    assert split_image("ghcr.io/x/agent") == ("ghcr.io/x/agent", "latest")
    assert split_image("localhost:5000/agent") == ("localhost:5000/agent", "latest")
    assert split_image("localhost:5000/agent:1.2") == ("localhost:5000/agent", "1.2")
    assert split_image("ghcr.io/x/agent:1.2@sha256:ab") == ("ghcr.io/x/agent", "1.2")


def test_only_the_published_image_with_the_socket_can_switch(monkeypatch):
    assert why_not(agent_info()) is None
    assert "not the published image" in why_not(agent_info("homeassistant-appdock-agent:local"))
    assert "socket" in why_not(agent_info(mounts=[]))
    monkeypatch.setenv("AGENT_SELF_UPDATE", "false")
    assert "AGENT_SELF_UPDATE" in why_not(agent_info())


def test_new_container_keeps_only_its_own_settings():
    config = new_config(agent_info(), OLD_IMAGE, NEW_IMAGE)
    assert config["Image"] == f"{PUBLISHED_IMAGE}:latest"  # same name, new version behind it
    assert config["Env"] == ["TZ=Europe/Amsterdam"]  # the new image brings its own PATH etc.
    assert config["Labels"] == {"com.docker.compose.service": "homeassistant-appdock-agent",
                                "com.docker.compose.config-hash": "h1"}
    assert "Cmd" not in config and "Entrypoint" not in config  # the new image's defaults
    assert config["HostConfig"]["RestartPolicy"] == {"Name": "unless-stopped"}
    assert config["NetworkingConfig"] == {"EndpointsConfig": {
        "agent_default": {"Aliases": ["homeassistant-appdock-agent"]}}}  # not the old id


def test_compose_labels_of_a_compose_built_image_are_kept():
    """Compose puts its labels on images it builds too; the published image has none."""
    compose = {"com.docker.compose.project": "agent",
               "com.docker.compose.service": "homeassistant-appdock-agent"}
    old = agent_info()
    old["Config"]["Labels"] |= compose
    old["Config"]["Env"].append("BUILT_HERE=1")
    built = {"Config": {**OLD_IMAGE["Config"], "Labels": IMAGE_LABELS | compose,
                        "Env": IMAGE_ENV + ["BUILT_HERE=1"]}}
    config = new_config(old, built, NEW_IMAGE)
    assert compose.items() <= config["Labels"].items()
    assert "org.opencontainers.image.title" not in config["Labels"]  # the new image's
    assert "BUILT_HERE=1" in config["Env"] and not any(
        e.startswith("PATH=") for e in config["Env"])


async def test_start_downloads_the_version_and_starts_the_helper(docker):
    await self_update.start(docker, "0.2.0")
    assert ("pull", f"{PUBLISHED_IMAGE}:0.2.0") in docker.log
    assert not [e for e in docker.log if e[0] == "tag"]  # the helper does that
    helper = docker.created["homeassistant-appdock-agent-updater"]
    # From the running agent's image: older versions don't have the helper.
    assert helper["Image"] == "sha256:old"
    assert helper["Cmd"][-2:] == ["abc123def456789", "0.2.0"]
    assert helper["HostConfig"]["Binds"] == ["/var/run/docker.sock:/var/run/docker.sock"]
    assert ("start", "/homeassistant-appdock-agent-updater") in docker.log


async def test_start_refuses_unknown_versions_and_local_builds(docker):
    with pytest.raises(SelfUpdateError, match="couldn't be downloaded"):
        await self_update.start(docker, "9.9.9")
    local = FakeDocker(agent_info("homeassistant-appdock-agent:local"))
    with pytest.raises(SelfUpdateError, match="not the published image"):
        await self_update.start(local, "0.2.0")
    assert not docker.created and not local.created


async def test_helper_swaps_the_agent(docker):
    await self_update.replace(docker, "abc123def456789", "0.2.0")
    assert docker.log[:4] == [
        ("stop", "/homeassistant-appdock-agent"),
        ("rename", "/homeassistant-appdock-agent", "homeassistant-appdock-agent-old"),
        # The Compose file's image name (:latest) now means 0.2.0.
        ("tag", f"{PUBLISHED_IMAGE}:0.2.0", f"{PUBLISHED_IMAGE}:latest"),
        ("create", "homeassistant-appdock-agent"),
    ]
    # The app network keeps the Supervisor's address and alias.
    assert ("connect", "appdock", {"Aliases": ["supervisor"],
                                   "IPAMConfig": {"IPv4Address": "172.30.32.2"}}) in docker.log
    assert docker.log[-1] == ("delete", "/homeassistant-appdock-agent-old")
    names = [c.info["Name"] for c in docker.containers.items.values()]
    assert names == ["/homeassistant-appdock-agent"]


async def test_helper_puts_the_old_agent_back_when_the_new_one_fails(docker):
    docker.new_agent_crashes = True
    with pytest.raises(RuntimeError, match="stopped right after starting"):
        await self_update.replace(docker, "abc123def456789", "0.2.0")
    assert docker.log[-4:] == [
        ("delete", "/homeassistant-appdock-agent"),
        ("tag", "sha256:old", f"{PUBLISHED_IMAGE}:latest"),  # the name back on the old image
        ("rename", "/homeassistant-appdock-agent-old", "homeassistant-appdock-agent"),
        ("start", "/homeassistant-appdock-agent"),
    ]
    assert docker.old.info["State"]["Running"] and docker.old.info["Name"] == \
        "/homeassistant-appdock-agent"


async def test_a_new_agent_that_keeps_restarting_counts_as_failed(docker):
    """With restart: unless-stopped, Docker restarts a crashing agent at once."""
    real_start = FakeContainer.start

    async def start_restarting(self):
        await real_start(self)
        if self.info["Name"] == "/homeassistant-appdock-agent" and self is not docker.old:
            self.info["RestartCount"] = 1  # crashed once already, running again

    FakeContainer.start = start_restarting
    try:
        with pytest.raises(RuntimeError, match="stopped right after starting"):
            await self_update.replace(docker, "abc123def456789", "0.2.0")
    finally:
        FakeContainer.start = real_start
    assert docker.old.info["Name"] == "/homeassistant-appdock-agent"


async def test_new_agent_collects_the_finished_helper(docker, caplog):
    await self_update.start(docker, "0.2.0")
    helper = await docker.containers.get("homeassistant-appdock-agent-updater")
    helper.info["State"] = {"Running": False}
    caplog.set_level("INFO")
    await self_update.collect_helpers(docker)
    assert "now runs version 0.2.0" in caplog.text
    with pytest.raises(DockerError):
        await docker.containers.get("homeassistant-appdock-agent-updater")


async def test_update_endpoint(aiohttp_client, manager):
    from tests.test_api import _paired

    from appdock_agent import __version__

    client, h, _ = await _paired(aiohttp_client, manager)
    resp = await client.post("/v1/agent/update", headers=h, json={"version": __version__})
    assert await resp.json() == {"started": False, "version": __version__}  # already there
    resp = await client.post("/v1/agent/update", headers=h, json={"version": "0.2.0"})
    assert resp.status == 400 and "no connection to Docker" in (await resp.json())["message"]
    info = await (await client.get("/v1/info", headers=h)).json()
    assert info["self_update"]["possible"] is False
