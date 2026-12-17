"""Installing a specific version: only versions with an image for this computer."""

from __future__ import annotations

import pytest

from appdock_agent.manager import AppError
from appdock_agent.store import repository_id
from appdock_agent.versions import installable_versions, version_key

MOSQ = f"{repository_id('https://github.com/example/apps')}_mosquitto"
IMAGE = "homeassistant/amd64-addon-mosquitto"


class FakeRegistry:
    def __init__(self, tags, no_image=()):
        self._tags, self.no_image, self.lookups = tags, set(no_image), []

    async def tags(self, image):
        return self._tags

    async def download_size(self, image, tag, arch):
        self.lookups.append(tag)
        if tag in self.no_image:
            raise RuntimeError(f"no {arch} image")
        return 1000


def test_version_key_orders_numerically():
    assert sorted(["6.10.0", "6.9.1", "6.5.0", "10.0"], key=version_key) == [
        "6.5.0", "6.9.1", "6.10.0", "10.0"]


async def test_only_real_versions_with_an_image_up_to_the_current_one():
    registry = FakeRegistry(
        ["latest", "dev", "6.5.0", "6.4.3", "6.4.2", "6.6.0", "6.4.1", "sha-abc123", "6.3.0"],
        no_image={"6.4.2"})  # not built for this architecture
    versions = await installable_versions(registry, IMAGE, "6.5.0", "amd64")
    # 6.6.0 is newer than the repository offers; tags that aren't versions are skipped.
    assert versions == ["6.5.0", "6.4.3", "6.4.1", "6.3.0"]
    assert "latest" not in registry.lookups and "6.6.0" not in registry.lookups


async def test_images_per_architecture_need_no_check_per_version():
    registry = FakeRegistry(["6.5.0", "6.4.3", "latest"], no_image={"6.4.3"})
    versions = await installable_versions(registry, IMAGE, "6.5.0", "amd64", per_arch=True)
    assert versions == ["6.5.0", "6.4.3"] and registry.lookups == []


async def test_install_an_older_version(manager):
    manager.registry = FakeRegistry(["6.5.0", "6.4.3"])
    assert await manager.available_versions(MOSQ) == ["6.5.0", "6.4.3"]
    await manager.install(MOSQ, approved=["auth_api"], version="6.4.3")
    rec = manager.state.apps[MOSQ]
    assert rec["version"] == "6.4.3"
    assert manager.backend.pulled[-1] == f"{IMAGE}:6.4.3"
    # Restarts and rebuilds keep that version; the newer one shows as an update.
    assert manager.installed_definition(MOSQ).version == "6.4.3"
    assert (await manager.info(MOSQ))["version"] == "6.4.3"


async def test_a_version_without_an_image_is_refused(manager):
    # One image for all architectures: each version is checked for this computer's.
    manager.store.apps[MOSQ].config["image"] = "ghcr.io/example/mosquitto"
    manager.registry = FakeRegistry(["6.5.0", "6.4.3"], no_image={"6.4.3"})
    with pytest.raises(AppError, match="can't be installed"):
        await manager.install(MOSQ, approved=["auth_api"], version="6.4.3")
    with pytest.raises(AppError, match="can't be installed"):
        await manager.install(MOSQ, approved=["auth_api"], version="9.9.9")
    assert MOSQ not in manager.state.apps


async def test_registry_unreachable_offers_the_current_version(manager):
    class Down(FakeRegistry):
        async def tags(self, image):
            raise RuntimeError("offline")

    manager.registry = Down([])
    assert await manager.available_versions(MOSQ) == ["6.5.0"]


async def test_versions_endpoint(aiohttp_client, manager):
    from tests.test_api import _paired

    manager.registry = FakeRegistry(["6.5.0", "6.4.3", "latest"])
    client, h, _ = await _paired(aiohttp_client, manager)
    resp = await client.get(f"/v1/store/{MOSQ}/versions", headers=h)
    assert await resp.json() == {"versions": ["6.5.0", "6.4.3"]}
    resp = await client.post(f"/v1/apps/{MOSQ}/install", headers=h,
                             json={"approve": ["auth_api"], "version": "6.4.3"})
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["version"] == "6.4.3"
