"""Hatyai City Climate: catalog-only.

The provider closed its public API, so there is no image, capture time or
status to report.  Each camera links to its page on the provider's site.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sindhu.config.provider_urls import DEFAULT_HATYAI_CCTV_BASE_URL
from sindhu.services.cctv_catalog import (
    HATYAI_CAMERAS,
    HATYAI_REGISTRY_VERSION,
    HATYAI_SOURCE,
)
from sindhu.services.cctv_providers.base import CctvProvider
from sindhu.services.cctv_providers.transport import iso

HATYAI_CCTV_BASE_URL = DEFAULT_HATYAI_CCTV_BASE_URL
HATYAI_SOURCE_PATH = "/flood/map/camera"
HATYAI_DETAIL_PATH = "/cameras"


class HatyaiProvider(CctvProvider):
    source = HATYAI_SOURCE
    provider_name = "Hatyai City Climate"
    registry_version = HATYAI_REGISTRY_VERSION
    cameras = HATYAI_CAMERAS

    def source_url(self) -> str:
        return self.url(HATYAI_SOURCE_PATH)

    def detail_url(self, camera: Mapping[str, Any]) -> str:
        return self.url(f"{HATYAI_DETAIL_PATH}/{camera['slug']}")

    async def latest(self) -> list[dict[str, Any]]:
        fetched_at = iso(self.now())
        return [self.base_record(c, fetched_at=fetched_at) for c in HATYAI_CAMERAS]
