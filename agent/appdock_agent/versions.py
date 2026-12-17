"""Which versions of an app can be installed: the ones with an image for this computer."""

from __future__ import annotations

import asyncio
import re

# Tags that are version numbers (1.2, 6.3.2, 2024.12.0, 4.2.1-1), not "latest" or "dev".
VERSION_TAG = re.compile(r"^v?\d+(\.\d+)+(-\d+)?$")
MAX_VERSIONS = 15  # newest first; older ones are rarely wanted and each costs a lookup


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


async def installable_versions(
    registry, image: str, current: str, arch: str, per_arch: bool = False,
) -> list[str]:
    """Versions up to the current one (newest first) whose image exists for arch.

    The repository's version is the newest offered: newer tags may be test builds the
    repository doesn't offer yet. per_arch: the image name already names the
    architecture (an "{arch}" image), so every tag of it is for this computer.
    """
    tags = set(await registry.tags(image))
    candidates = sorted(
        {t for t in tags if VERSION_TAG.match(t) and version_key(t) <= version_key(current)},
        key=version_key, reverse=True,
    )[:MAX_VERSIONS]
    if per_arch:
        return candidates
    limit = asyncio.Semaphore(8)

    async def has_image(tag: str) -> bool:
        async with limit:
            try:
                await registry.download_size(image, tag, arch)
            except Exception:  # noqa: BLE001 - no image for this arch, or not readable
                return False
            return True

    found = await asyncio.gather(*(has_image(t) for t in candidates))
    return [t for t, ok in zip(candidates, found) if ok]
