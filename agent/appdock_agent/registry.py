"""Download sizes of app images, read from their registry (no image pull needed)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
# Our arch names -> OCI platform (architecture, variant)
PLATFORM = {"amd64": ("amd64", None), "aarch64": ("arm64", None), "armv7": ("arm", "v7")}


def parse_reference(image: str) -> tuple[str, str]:
    """('registry host', 'repository path') for an image name without tag."""
    first, _, rest = image.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return first, rest
    repo = image if "/" in image else f"library/{image}"
    return "registry-1.docker.io", repo


def _bearer_params(header: str) -> dict[str, str]:
    return dict(re.findall(r'(\w+)="([^"]*)"', header))


class SizeCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data: dict[str, int] = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def get(self, key: str) -> int | None:
        return self.data.get(key)

    def set(self, key: str, value: int) -> None:
        self.data[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data))


class RegistryClient:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session
        self._tokens: dict[str, str] = {}

    async def _get(self, registry: str, repo: str, ref: str) -> dict[str, Any]:
        url = f"https://{registry}/v2/{repo}/manifests/{ref}"
        headers = {"Accept": ACCEPT}
        if token := self._tokens.get(f"{registry}/{repo}"):
            headers["Authorization"] = f"Bearer {token}"
        async with self.session.get(url, headers=headers) as resp:
            if resp.status == 401 and "Authorization" not in headers:
                params = _bearer_params(resp.headers.get("WWW-Authenticate", ""))
                if "realm" not in params:
                    raise RuntimeError("registry wants an unknown kind of login")
                query = {k: v for k, v in params.items() if k in ("service", "scope")}
                query.setdefault("scope", f"repository:{repo}:pull")
                async with self.session.get(params["realm"], params=query) as tresp:
                    tdata = await tresp.json(content_type=None)
                self._tokens[f"{registry}/{repo}"] = tdata.get("token") or tdata.get("access_token")
                return await self._get(registry, repo, ref)
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def download_size(self, image: str, tag: str, arch: str) -> int:
        """Compressed size in bytes of the image for this architecture."""
        registry, repo = parse_reference(image)
        manifest = await self._get(registry, repo, tag)
        if "manifests" in manifest:  # multi-arch index: pick ours
            want_arch, want_variant = PLATFORM.get(arch, (arch, None))
            for entry in manifest["manifests"]:
                plat = entry.get("platform") or {}
                if plat.get("os", "linux") == "linux" and plat.get("architecture") == want_arch and (
                    want_variant is None or plat.get("variant") in (want_variant, None)
                ):
                    manifest = await self._get(registry, repo, entry["digest"])
                    break
            else:
                raise RuntimeError(f"no {arch} image")
        layers = manifest.get("layers") or []
        return sum(int(layer.get("size", 0)) for layer in layers) + int(
            (manifest.get("config") or {}).get("size", 0))


async def fill_sizes(client: RegistryClient, cache: SizeCache, wanted: list[tuple[str, str, str]],
                     concurrency: int = 4) -> None:
    """Look up sizes that aren't cached yet; failures are skipped quietly."""
    sem = asyncio.Semaphore(concurrency)

    async def one(image: str, tag: str, arch: str) -> None:
        key = f"{image}:{tag}:{arch}"
        if cache.get(key) is not None:
            return
        async with sem:
            try:
                size = await asyncio.wait_for(client.download_size(image, tag, arch), 20)
            except Exception as err:  # noqa: BLE001 - sizes are a nice-to-have
                _LOGGER.debug("No size for %s: %s", key, err)
                return
            cache.set(key, size)

    await asyncio.gather(*(one(*w) for w in wanted))
