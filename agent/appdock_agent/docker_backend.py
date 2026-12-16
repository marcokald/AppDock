"""Thin wrapper around aiodocker for the operations the agent needs."""

from __future__ import annotations

import ipaddress
import logging
import re
import time
from datetime import datetime
import os
from pathlib import Path
from typing import Any, Callable

import aiodocker
from aiodocker.exceptions import DockerError

_LOGGER = logging.getLogger(__name__)

# The app network has the same layout as on Home Assistant OS. Apps get addresses from
# IP_RANGE only, so the Supervisor's address (the agent) always stays free.
SUBNET = "172.30.32.0/23"
IP_RANGE = "172.30.33.0/24"
GATEWAY = "172.30.32.1"
BRIDGE_NAME = "hassio"  # host-network apps such as Tailscale look for this interface


class DockerBackend:
    def __init__(self, url: str) -> None:
        self.docker = aiodocker.Docker(url=url)
        self._mounts: list[tuple[str, str]] = []  # (agent path, host path)
        self.own_ip: str | None = None
        # The agent shares the host's kernel: if it has no IPv6, neither do the apps.
        self.ipv6 = Path("/proc/sys/net/ipv6").exists()

    async def close(self) -> None:
        await self.docker.close()

    # --- host path resolution -------------------------------------------------
    async def load_own_mounts(self, network: str) -> None:
        """Inspect the agent's own container.

        Records its mounts (to map agent paths to host paths) and its IP address on the
        app network (used by host-network apps to reach the emulated Supervisor).
        """
        own_id = os.environ.get("AGENT_CONTAINER", os.environ.get("HOSTNAME", ""))
        try:
            info = await self.docker.containers.get(own_id)
            data = info._container  # noqa: SLF001 - aiodocker keeps the inspect result here
            if "Mounts" not in data:
                data = await info.show()
        except DockerError as err:
            raise RuntimeError(
                "The agent could not inspect its own container. Set AGENT_CONTAINER to "
                "the agent's container name."
            ) from err
        self._mounts = sorted(
            ((m["Destination"], m["Source"]) for m in data.get("Mounts", [])),
            key=lambda m: len(m[0]),
            reverse=True,
        )
        networks = data.get("NetworkSettings", {}).get("Networks", {})
        if network not in networks:
            await self._join_network(network, data["Id"])
            data = await (await self.docker.containers.get(data["Id"])).show()
            networks = data.get("NetworkSettings", {}).get("Networks", {})
        self.own_ip = networks[network].get("IPAddress") or None
        _LOGGER.debug("Agent mounts: %s, IP on %s: %s", self._mounts, network, self.own_ip)

    async def _join_network(self, network: str, container_id: str) -> None:
        """Attach the agent to the app network, creating the network if needed.

        The agent takes the Supervisor's address (the second one in the subnet) with the
        alias "supervisor", so no network setup is needed in the Compose file.
        """
        try:
            net = await self.docker.networks.get(network)
        except DockerError as err:
            if err.status != 404:
                raise
            net = await self._create_network(network)
        info = await net.show()
        subnet = ((info.get("IPAM") or {}).get("Config") or [{}])[0].get("Subnet")
        endpoint: dict[str, Any] = {"Aliases": ["supervisor"]}
        if subnet:
            ip = str(ipaddress.ip_network(subnet).network_address + 2)
            endpoint["IPAMConfig"] = {"IPv4Address": ip}
        try:
            await net.connect({"Container": container_id, "EndpointConfig": endpoint})
        except DockerError as err:
            if "IPAMConfig" not in endpoint:
                raise
            # The address is taken: join anyway; a warning about it follows at startup.
            _LOGGER.debug("Couldn't join %s at %s: %s", network, endpoint["IPAMConfig"], err)
            endpoint.pop("IPAMConfig")
            await net.connect({"Container": container_id, "EndpointConfig": endpoint})
        _LOGGER.info("Joined the app network %s", network)

    async def _create_network(self, network: str) -> Any:
        config = {
            "Name": network, "Driver": "bridge", "CheckDuplicate": True,
            "Options": {"com.docker.network.bridge.name": BRIDGE_NAME},
            "IPAM": {"Config": [{"Subnet": SUBNET, "IPRange": IP_RANGE, "Gateway": GATEWAY}]},
        }
        try:
            net = await self.docker.networks.create(config)
        except DockerError as err:
            # For example: a "hassio" interface already exists for another network.
            _LOGGER.warning("Couldn't create network %s (%s); trying again without the "
                            "bridge name %s", network, err.message, BRIDGE_NAME)
            config.pop("Options")
            try:
                net = await self.docker.networks.create(config)
            except DockerError as err2:
                raise RuntimeError(
                    f"Couldn't create the Docker network '{network}' ({SUBNET}): "
                    f"{err2.message}. If another network uses that subnet, attach the "
                    "agent to a network of your own and set APP_NETWORK to its name."
                ) from err2
        _LOGGER.info("Created the app network %s (%s)", network, SUBNET)
        return net

    def host_path(self, agent_path: Path | str) -> str | None:
        """Translate a path inside the agent container to the matching host path."""
        p = str(agent_path)
        for dest, source in self._mounts:
            if p == dest or p.startswith(dest.rstrip("/") + "/"):
                return source + p[len(dest):]
        return None

    # --- containers -----------------------------------------------------------
    async def pull(
        self, image_with_tag: str, on_progress: Callable[[dict[str, Any]], None] | None = None
    ) -> None:
        """docker pull; on_progress gets each event of Docker's progress stream."""
        image, _, tag = image_with_tag.rpartition(":")
        _LOGGER.info("Pulling %s", image_with_tag)
        async for event in self.docker.images.pull(image, tag=tag, stream=True):
            if "error" in event:  # older aiodocker versions don't raise for these
                raise RuntimeError(f"Downloading {image_with_tag} failed: {event['error']}")
            if on_progress:
                on_progress(event)

    async def image_exists(self, image_with_tag: str) -> bool:
        try:
            await self.docker.images.inspect(image_with_tag)
            return True
        except DockerError:
            return False

    async def build(self, context: Path, tag: str, buildargs: dict[str, str]) -> None:
        """docker build of an app folder (Dockerfile + build.yaml args)."""
        import io
        import tarfile

        def make_tar() -> io.BytesIO:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                tar.add(context, arcname=".")
            buf.seek(0)
            return buf

        import asyncio

        fileobj = await asyncio.to_thread(make_tar)
        output = await self.docker.images.build(
            fileobj=fileobj, encoding="application/x-tar", tag=tag,
            buildargs=buildargs, rm=True, forcerm=True, pull=True,
        )
        for line in output:
            if "error" in line:
                raise RuntimeError(f"Building {tag} failed: {line.get('error', '').strip()}")
        _LOGGER.info("Built %s", tag)

    async def get(self, name: str):
        try:
            return await self.docker.containers.get(name)
        except DockerError as err:
            if err.status == 404:
                return None
            raise

    async def recreate(self, name: str, spec: dict[str, Any]) -> None:
        existing = await self.get(name)
        if existing:
            await existing.delete(force=True)
        await self.docker.containers.create(config=spec, name=name)

    async def start(self, name: str) -> None:
        c = await self.get(name)
        if not c:
            raise LookupError(f"container {name} does not exist")
        await c.start()

    async def stop(self, name: str, timeout: int = 10) -> None:
        c = await self.get(name)
        if c:
            await c.stop(t=timeout)

    async def remove(self, name: str) -> None:
        c = await self.get(name)
        if c:
            await c.delete(force=True)

    async def state(self, name: str) -> str:
        c = await self.get(name)
        if not c:
            return "missing"
        info = await c.show()
        return "started" if info["State"].get("Running") else "stopped"

    async def status(self, name: str) -> dict:
        """state, seconds since it started (when running) and health check status."""
        c = await self.get(name)
        if not c:
            return {"state": "missing", "uptime": None, "health": None}
        st = (await c.show())["State"]
        uptime = None
        if st.get("Running") and st.get("StartedAt"):
            started = re.sub(r"(\.\d{6})\d*", r"\1", st["StartedAt"]).replace("Z", "+00:00")
            try:
                uptime = time.time() - datetime.fromisoformat(started).timestamp()
            except ValueError:
                pass
        return {"state": "started" if st.get("Running") else "stopped", "uptime": uptime,
                "health": (st.get("Health") or {}).get("Status")}

    async def ip_address(self, name: str, network: str) -> str | None:
        c = await self.get(name)
        if not c:
            return None
        info = await c.show()
        return info["NetworkSettings"]["Networks"].get(network, {}).get("IPAddress") or None

    async def published_ports(self, name: str) -> dict[str, int]:
        """{"10200/tcp": 49153} as actually published on the host."""
        c = await self.get(name)
        if not c:
            return {}
        info = await c.show()
        result = {}
        for key, bindings in (info["NetworkSettings"].get("Ports") or {}).items():
            if bindings:
                result[key] = int(bindings[0]["HostPort"])
        return result

    async def network_gateway(self, network: str) -> str | None:
        if getattr(self, "_gateway", None):
            return self._gateway
        try:
            info = await (await self.docker.networks.get(network)).show()
            self._gateway = (info["IPAM"]["Config"] or [{}])[0].get("Gateway")
        except DockerError:
            return None
        return self._gateway

    async def logs(self, name: str, tail: int = 200) -> str:
        c = await self.get(name)
        if not c:
            return ""
        lines = await c.log(stdout=True, stderr=True, tail=tail)
        return "".join(lines)
