from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from sindhu.schemas.visual_feeds import PublicVisualFeed
from sindhu.services.cctv_catalog import (
    DWR_CAMERAS,
    DWR_SOURCE,
    HATYAI_CAMERAS,
    HATYAI_SOURCE,
    RID_CAMERAS,
    RID_SOURCE,
    get_camera,
)
from sindhu.services.cctv_providers import dwr
from sindhu.services.cctv_sources import (
    BANGKOK,
    CctvSources,
    DWR_IMAGE_URL,
    DWR_LIST_URL,
    DWR_SNAPSHOT_URL,
    SourceError,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "cctv"
NOW = dt.datetime(2026, 9, 3, 4, 30, tzinfo=dt.timezone.utc)
DWR_ID = "0e976e02-8381-4f6e-988a-81ecbed96fb9"
DWR_OTHER_ID = "3e55f300-3d80-4520-acfa-7a12c2a6bef9"


def _json_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _response(request: httpx.Request, payload: object, status_code: int = 200):
    return httpx.Response(status_code, json=payload, request=request)


class CctvCatalogTests(unittest.TestCase):
    def test_catalog_is_exactly_42_hatyai_cctv_and_two_dwr_records(self):
        self.assertEqual(len(HATYAI_CAMERAS), 42)
        self.assertEqual(len(DWR_CAMERAS), 2)
        self.assertEqual(
            {camera["upstream_id"] for camera in DWR_CAMERAS},
            {DWR_ID, DWR_OTHER_ID},
        )
        self.assertNotIn("radartmd", {camera["slug"] for camera in HATYAI_CAMERAS})
        self.assertNotIn("weather", {camera["slug"] for camera in HATYAI_CAMERAS})

    def test_get_camera_returns_a_defensive_copy(self):
        camera = get_camera(HATYAI_SOURCE, "22")
        self.assertIsNotNone(camera)
        assert camera is not None
        camera["title_th"] = "mutated"
        self.assertNotEqual(get_camera(HATYAI_SOURCE, 22)["title_th"], "mutated")
        self.assertIsNone(get_camera("unknown", "22"))

    def test_rid_catalog_contains_only_the_hatyai_cctv_subset(self):
        self.assertEqual(len(RID_CAMERAS), 11)
        self.assertEqual(
            {camera["upstream_id"] for camera in RID_CAMERAS},
            {
                "STN04",
                "STN07",
                "STN08",
                "STN09",
                "TSL24",
                "TSL27",
                "TSL28",
                "TSL30",
                "TSL31",
                "TSL39",
                "TSL40",
            },
        )
        self.assertEqual(get_camera(RID_SOURCE, "stn04")["code"], "STN04")


class RidSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_catalog_marks_capture_time_unavailable_and_history_off(self):
        async def unexpected_request(_request: httpx.Request) -> httpx.Response:
            self.fail("RID catalog must not probe image endpoints")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(unexpected_request)
        ) as client:
            records = await CctvSources(client, clock=lambda: NOW).latest(RID_SOURCE)

        self.assertEqual(len(records), len(RID_CAMERAS))
        self.assertTrue(all(record["captured_at"] is None for record in records))
        self.assertTrue(all("image_checked_at" not in record for record in records))
        self.assertTrue(all(record["history_supported"] is False for record in records))


class HatyaiSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_is_catalog_only_and_makes_no_upstream_request(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise AssertionError("Hatyai API is closed; no request expected")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            records = await CctvSources(client=client, clock=lambda: NOW).latest(
                HATYAI_SOURCE
            )

        self.assertEqual(len(records), len(HATYAI_CAMERAS))
        for record in records:
            PublicVisualFeed.model_validate(record)
            self.assertIsNone(record["image_url"])
            self.assertIsNone(record["captured_at"])
            self.assertFalse(record["history_supported"])
        road30m = next(r for r in records if r["slug"] == "road30m")
        self.assertEqual(
            road30m["detail_url"], "https://hatyaicityclimate.org/cameras/road30m"
        )


class DwrSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_latest_filters_songkhla_known_identities_and_excludes_scoped_credentials(
        self,
    ):
        list_fixture = _json_fixture("dwr_list.json")
        paths = _json_fixture("dwr_snapshot_paths.json")
        calls: list[tuple[str, str, object]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path, request.content))
            if request.url == httpx.URL(DWR_LIST_URL):
                self.assertEqual(
                    json.loads(request.content),
                    {
                        "paginate": {"page": 1, "pageSize": 500, "orders": []},
                        "search": {},
                    },
                )
                return _response(request, list_fixture)
            if request.url.path == f"/api/public/reportCctv/snapshot/{DWR_ID}":
                return _response(request, paths[DWR_ID])
            self.fail(f"unexpected request path: {request.url.path}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            records = await CctvSources(client, clock=lambda: NOW).latest(DWR_SOURCE)

        self.assertEqual(len(records), 2)
        for record in records:
            PublicVisualFeed.model_validate(record)
            self.assertEqual(set(record["attribution"]), {"provider", "source_url"})
        self.assertEqual(
            next(record for record in records if record["upstream_id"] == DWR_ID)[
                "image_url"
            ],
            "/v1/visual-feeds/dwr/0e976e02-8381-4f6e-988a-81ecbed96fb9/snapshot?v=1788408000",
        )
        offline = next(
            record for record in records if record["upstream_id"] == DWR_OTHER_ID
        )
        self.assertEqual(offline["availability"], "offline")
        self.assertIsNone(offline["image_url"])
        serialized = json.dumps(records, ensure_ascii=False)
        self.assertNotIn("fixture-secret", serialized)
        self.assertNotIn("cctvSnapshotLink", serialized)
        self.assertNotIn("cctvVideoLink", serialized)
        self.assertNotIn("userinfo", serialized)
        self.assertEqual(len([call for call in calls if "snapshot" in call[1]]), 1)

    async def test_a_hung_snapshot_path_degrades_only_its_camera(self):
        list_fixture = _json_fixture("dwr_list.json")

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url == httpx.URL(DWR_LIST_URL):
                return _response(request, list_fixture)
            await asyncio.sleep(5)
            return _response(request, {})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with patch.object(dwr, "CAMERA_SNAPSHOT_BUDGET_SECONDS", 0.05):
                records = await CctvSources(client, clock=lambda: NOW).latest(
                    DWR_SOURCE
                )

        hung = next(record for record in records if record["upstream_id"] == DWR_ID)
        self.assertEqual(hung["availability"], "degraded")
        self.assertEqual(hung["provider_status"], "snapshot_unavailable")
        self.assertIsNone(hung["image_url"])

    async def test_snapshot_uses_validated_path_official_proxy_and_jpeg_validation(
        self,
    ):
        paths = _json_fixture("dwr_snapshot_paths.json")
        jpeg = base64.b64decode(
            (FIXTURES / "dwr_snapshot.jpg.b64").read_text(encoding="ascii")
        )
        observed: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                return _response(request, paths[DWR_ID])
            self.assertEqual(request.url, httpx.URL(DWR_IMAGE_URL))
            observed["json"] = json.loads(request.content)
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg; charset=binary"},
                content=jpeg,
                request=request,
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            body = await CctvSources(client, clock=lambda: NOW).snapshot(DWR_ID)
        self.assertEqual(body, jpeg)
        self.assertEqual(observed["json"], {"path": "/TA200303/2026/9/3/11_0.jpg"})

    async def _path_endpoint_client(self, path_answers, observed):
        """DWR mock whose snapshot-path endpoint answers from ``path_answers`` in order."""
        paths = _json_fixture("dwr_snapshot_paths.json")
        jpeg = base64.b64decode(
            (FIXTURES / "dwr_snapshot.jpg.b64").read_text(encoding="ascii")
        )
        answers = list(path_answers)

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                observed["path_calls"] = observed.get("path_calls", 0) + 1
                answer = answers.pop(0) if answers else answers_default
                if answer == "ok":
                    return _response(request, paths[DWR_ID])
                if answer == "malformed":
                    return _response(request, {"value": "/not/a/valid/path.jpg"})
                return httpx.Response(answer, request=request)
            observed["image_json"] = json.loads(request.content)
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg"},
                content=jpeg,
                request=request,
            )

        answers_default = 404
        return httpx.AsyncClient(transport=httpx.MockTransport(handler)), jpeg

    async def test_snapshot_path_is_retried_after_a_transient_failure(self):
        observed: dict[str, object] = {}
        client, jpeg = await self._path_endpoint_client([404, "ok"], observed)
        with patch("sindhu.services.cctv_providers.dwr.SNAPSHOT_PATH_RETRY_DELAY", 0):
            async with client:
                body = await CctvSources(client, clock=lambda: NOW).snapshot(DWR_ID)

        self.assertEqual(body, jpeg)
        self.assertEqual(observed["path_calls"], 2)

    async def test_snapshot_path_gives_up_after_three_attempts(self):
        observed: dict[str, object] = {}
        client, _ = await self._path_endpoint_client([], observed)
        with patch("sindhu.services.cctv_providers.dwr.SNAPSHOT_PATH_RETRY_DELAY", 0):
            async with client:
                with self.assertRaises(SourceError) as error:
                    await CctvSources(client, clock=lambda: NOW).snapshot(DWR_ID)

        self.assertEqual(error.exception.code, "upstream_http_error")
        self.assertEqual(observed["path_calls"], 3)

    async def test_malformed_snapshot_path_is_not_retried(self):
        observed: dict[str, object] = {}
        client, _ = await self._path_endpoint_client(["malformed", "ok"], observed)
        with patch("sindhu.services.cctv_providers.dwr.SNAPSHOT_PATH_RETRY_DELAY", 0):
            async with client:
                with self.assertRaises(SourceError) as error:
                    await CctvSources(client, clock=lambda: NOW).snapshot(DWR_ID)

        self.assertEqual(error.exception.code, "invalid_snapshot_path")
        self.assertEqual(observed["path_calls"], 1)

    async def test_snapshot_token_is_the_validated_path_and_skips_the_lookup(self):
        observed: dict[str, object] = {}
        client, jpeg = await self._path_endpoint_client(["ok"], observed)
        async with client:
            sources = CctvSources(client, clock=lambda: NOW)
            token = await sources.snapshot_token(DWR_ID)
            body = await sources.snapshot(DWR_ID, token)

        self.assertEqual(token, "/TA200303/2026/9/3/11_0.jpg")
        self.assertEqual(body, jpeg)
        self.assertEqual(observed["path_calls"], 1)
        self.assertEqual(observed["image_json"], {"path": token})

    async def test_snapshot_rejects_a_token_for_another_camera(self):
        observed: dict[str, object] = {}
        client, _ = await self._path_endpoint_client([], observed)
        async with client:
            with self.assertRaises(SourceError) as error:
                await CctvSources(client, clock=lambda: NOW).snapshot(
                    DWR_ID, "/TA200304/2026/9/3/11_0.jpg"
                )

        self.assertEqual(error.exception.code, "invalid_snapshot_path")
        self.assertNotIn("image_json", observed)

    async def test_snapshot_rejects_redirect_mime_magic_and_size(self):
        async def redirect_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302,
                headers={"location": "https://evil.invalid/secret"},
                request=request,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(redirect_handler)
        ) as client:
            with self.assertRaises(SourceError) as error:
                await CctvSources(client).snapshot(DWR_ID)
        self.assertEqual(error.exception.code, "redirect_rejected")

        async def invalid_response_handler(
            request: httpx.Request,
        ) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                return _response(request, {"value": "/TA200303/2026/9/3/11_0.jpg"})
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                content=b"\xff\xd8\xff",
                request=request,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(invalid_response_handler)
        ) as client:
            with self.assertRaises(SourceError) as mime_error:
                await CctvSources(client).snapshot(DWR_ID)
        self.assertEqual(mime_error.exception.code, "invalid_jpeg")

        async def bad_magic_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                return _response(request, {"value": "/TA200303/2026/9/3/11_0.jpg"})
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg"},
                content=b"not-a-jpeg",
                request=request,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(bad_magic_handler)
        ) as client:
            with self.assertRaises(SourceError) as magic_error:
                await CctvSources(client).snapshot(DWR_ID)
        self.assertEqual(magic_error.exception.code, "invalid_jpeg")

        async def oversized_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                return _response(request, {"value": "/TA200303/2026/9/3/11_0.jpg"})
            return httpx.Response(
                200,
                headers={"content-type": "image/jpeg"},
                content=b"\xff\xd8\xff" + b"x" * (2 * 1024 * 1024),
                request=request,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(oversized_handler)
        ) as client:
            with self.assertRaises(SourceError) as size_error:
                await CctvSources(client).snapshot(DWR_ID)
        self.assertEqual(size_error.exception.code, "response_too_large")

    async def test_snapshot_rejects_untrusted_or_malformed_paths_before_proxy(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(f"/snapshot/{DWR_ID}"):
                return _response(
                    request,
                    {
                        "value": "https://camera.invalid/image.jpg?password=fixture-secret"
                    },
                )
            self.fail("proxy must not receive an invalid path")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(SourceError) as error:
                await CctvSources(client).snapshot(DWR_ID)
        self.assertEqual(error.exception.code, "invalid_snapshot_path")
        self.assertNotIn("fixture-secret", str(error.exception))


if __name__ == "__main__":
    unittest.main()
