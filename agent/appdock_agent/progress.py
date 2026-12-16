"""Download progress of an image pull, read from Docker's pull event stream."""

from __future__ import annotations

from typing import Any

# Docker statuses after which a layer is fully downloaded.
_DOWNLOADED = {"Download complete", "Verifying Checksum", "Extracting", "Pull complete"}


class PullProgress:
    """Bytes downloaded of one image, layer by layer.

    Docker reports a layer's size only once that layer starts downloading. Until every
    layer has reported one, the image's download size from the registry (if known) is
    the better total, so the percentage doesn't jump backwards.
    """

    def __init__(self, expected_total: int | None = None) -> None:
        self.expected_total = expected_total
        self.pending: set[str] = set()  # layers to download
        self.layers: dict[str, list[int]] = {}  # layer id -> [downloaded, size]
        self.extracting = False

    def feed(self, event: dict[str, Any]) -> None:
        layer = event.get("id")
        status = event.get("status", "")
        if not layer or status.startswith(("Pulling from", "Digest:", "Status:")):
            return
        detail = event.get("progressDetail") or {}
        if status in ("Pulling fs layer", "Waiting"):
            self.pending.add(layer)
        elif status == "Downloading" and detail.get("total"):
            self.pending.add(layer)
            self.layers[layer] = [int(detail.get("current") or 0), int(detail["total"])]
        elif status in _DOWNLOADED and layer in self.layers:
            self.layers[layer][0] = self.layers[layer][1]
        if status in ("Extracting", "Pull complete"):
            self.extracting = True

    def snapshot(self) -> dict[str, Any]:
        downloaded = sum(done for done, _ in self.layers.values())
        known = sum(size for _, size in self.layers.values())
        if self.pending and self.pending <= self.layers.keys():
            total: int | None = known  # every layer has reported its size
        elif self.expected_total:
            total = max(known, self.expected_total)
        else:
            total = None
        finished = bool(self.layers) and all(d >= s for d, s in self.layers.values())
        if self.extracting and finished and self.pending <= self.layers.keys():
            return {"phase": "extracting", "downloaded": downloaded, "total": known}
        return {"phase": "downloading", "downloaded": downloaded, "total": total}
