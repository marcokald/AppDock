"""The agent joins (and if needed creates) the app network by itself."""

from __future__ import annotations

from aiodocker.exceptions import DockerError

from appdock_agent import docker_backend
from appdock_agent.docker_backend import DockerBackend


class FakeNetwork:
    def __init__(self, docker, config):
        self.docker, self.config, self.connected = docker, config, []

    async def show(self):
        return {"Name": self.config["Name"], "IPAM": self.config["IPAM"]}

    async def connect(self, config):
        ip = config["EndpointConfig"].get("IPAMConfig", {}).get("IPv4Address")
        if ip in self.docker.taken:
            raise DockerError(400, {"message": "Address already in use"})
        self.connected.append(config)
        self.docker.container["NetworkSettings"]["Networks"][self.config["Name"]] = {
            "IPAddress": ip or "172.30.33.7"}


class FakeNetworks:
    def __init__(self, docker):
        self.docker, self.items, self.refuse_bridge_name = docker, {}, False

    async def get(self, name):
        if name not in self.items:
            raise DockerError(404, {"message": "network not found"})
        return self.items[name]

    async def create(self, config):
        if self.refuse_bridge_name and "Options" in config:
            raise DockerError(400, {"message": "bridge name hassio already in use"})
        self.items[config["Name"]] = FakeNetwork(self.docker, config)
        return self.items[config["Name"]]


class FakeContainer:
    def __init__(self, data):
        self._container = data

    async def show(self):
        return self._container


class FakeContainers:
    def __init__(self, docker):
        self.docker = docker

    async def get(self, _id):
        return FakeContainer(self.docker.container)


class FakeDocker:
    def __init__(self):
        self.taken: set[str] = set()
        self.container = {"Id": "abc123", "Mounts": [],
                          "NetworkSettings": {"Networks": {"appdock_default": {}}}}
        self.networks = FakeNetworks(self)
        self.containers = FakeContainers(self)


def _backend() -> tuple[DockerBackend, FakeDocker]:
    backend = DockerBackend.__new__(DockerBackend)
    backend.docker = FakeDocker()
    backend._mounts, backend.own_ip = [], None
    return backend, backend.docker


async def test_creates_and_joins_the_app_network():
    backend, docker = _backend()
    await backend.load_own_mounts("appdock")
    net = docker.networks.items["appdock"]
    assert net.config["IPAM"]["Config"] == [{
        "Subnet": "172.30.32.0/23", "IPRange": "172.30.33.0/24", "Gateway": "172.30.32.1"}]
    assert net.config["Options"] == {"com.docker.network.bridge.name": "hassio"}
    assert net.connected[0]["EndpointConfig"] == {
        "Aliases": ["supervisor"], "IPAMConfig": {"IPv4Address": "172.30.32.2"}}
    assert backend.own_ip == "172.30.32.2"


async def test_joins_an_existing_network_and_leaves_it_alone():
    backend, docker = _backend()
    await docker.networks.create({"Name": "mine", "IPAM": {"Config": [{"Subnet": "10.5.0.0/24"}]}})
    await backend.load_own_mounts("mine")
    assert list(docker.networks.items) == ["mine"]
    assert backend.own_ip == "10.5.0.2"
    # Already attached (for example through the Compose file): nothing to do.
    await backend.load_own_mounts("mine")
    assert len(docker.networks.items["mine"].connected) == 1


async def test_address_taken_or_bridge_name_in_use():
    backend, docker = _backend()
    docker.taken.add("172.30.32.2")
    docker.networks.refuse_bridge_name = True
    await backend.load_own_mounts("appdock")
    net = docker.networks.items["appdock"]
    assert "Options" not in net.config
    assert net.connected[0]["EndpointConfig"] == {"Aliases": ["supervisor"]}
    assert backend.own_ip == "172.30.33.7"  # startup then warns about the address


def test_layout_matches_home_assistant_os():
    assert (docker_backend.SUBNET, docker_backend.GATEWAY) == ("172.30.32.0/23", "172.30.32.1")
