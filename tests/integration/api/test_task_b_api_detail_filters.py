"""Task B integration coverage for the detail fields exposed by the read API."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from korean_rental_etl.api.server import create_server

if TYPE_CHECKING:
    import psycopg


@pytest.mark.integration
class TestDetailApi:
    @pytest.fixture(autouse=True)
    def seeded_server(self, test_conn: psycopg.Connection):
        with test_conn.cursor() as cur:
            cur.execute("SELECT id FROM public.sources WHERE name = 'svkoreans'")
            source_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO public.listings
                    (source_id, source_listing_id, url, title_ko, city, category,
                     bedrooms, bathrooms, size_sqft, property_type_raw,
                     posted_at_utc, is_active)
                VALUES
                    (%(s)s, 'd-null', 'https://example.test/d-null', '정보 없음', 'Irvine',
                     'apartment', NULL, NULL, NULL, NULL, %(t)s, TRUE),
                    (%(s)s, 'd-zero', 'https://example.test/d-zero', '스튜디오', 'Irvine',
                     'apartment', 0, 1, 450, '스튜디오', %(t)s, TRUE),
                    (%(s)s, 'd-two', 'https://example.test/d-two', '투베드', 'Irvine',
                     'apartment', 2, 2.5, 1250, '아파트', %(t)s, TRUE),
                    (%(s)s, 'd-inactive', 'https://example.test/d-inactive', '비활성', 'Irvine',
                     'apartment', 3, 2, 1500, '하우스', %(t)s, FALSE)
                """,
                {"s": source_id, "t": datetime(2026, 5, 1, tzinfo=UTC)},
            )
            test_conn.commit()

        server = create_server("127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.base_url = f"http://127.0.0.1:{server.server_port}"
        yield
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def _get(self, path: str) -> list[dict[str, Any]]:
        url = f"{self.base_url}{urllib.parse.quote(path, safe='/?=&')}"
        with urllib.request.urlopen(url, timeout=10) as response:
            return json.loads(response.read())

    def _ids(self, path: str) -> set[str]:
        return {item["source_listing_id"] for item in self._get(path)}

    def test_detail_fields_are_returned_as_json_numbers(self) -> None:
        item = self._get("/listings?q=투베드")[0]

        assert item["bedrooms"] == 2
        assert item["bathrooms"] == 2.5
        assert item["size_sqft"] == 1250
        assert item["property_type_raw"] == "아파트"
        assert isinstance(item["bathrooms"], float)

    def test_missing_detail_fields_serialize_as_null(self) -> None:
        item = self._get("/listings?q=정보 없음")[0]

        assert item["bedrooms"] is None
        assert item["bathrooms"] is None
        assert item["size_sqft"] is None
        assert item["property_type_raw"] is None

    def test_bedrooms_min_zero_keeps_studios_but_drops_unknown_counts(self) -> None:
        ids = self._ids("/listings?bedrooms_min=0")

        assert "d-zero" in ids, "a studio (0 bedrooms) must satisfy bedrooms_min=0"
        assert "d-two" in ids
        assert "d-null" not in ids, "listings with unknown bedroom counts must not match"

    def test_bedrooms_min_filters_by_count(self) -> None:
        assert self._ids("/listings?bedrooms_min=2") == {"d-two"}
        assert self._ids("/listings?bedrooms_min=4") == set()

    def test_bedrooms_min_combines_with_other_filters(self) -> None:
        assert self._ids("/listings?bedrooms_min=1&active=0") == {"d-inactive"}
        assert self._ids("/listings?bedrooms_min=2&city=Irvine") == {"d-two"}
        assert self._ids("/listings?bedrooms_min=2&city=Chicago") == set()

    @pytest.mark.parametrize("value", ["abc", "-1", "2.5"])
    def test_invalid_bedrooms_min_is_rejected(self, value: str) -> None:
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            self._get(f"/listings?bedrooms_min={value}")

        assert excinfo.value.code == 400

    def test_empty_bedrooms_min_is_ignored(self) -> None:
        ids = self._ids("/listings?bedrooms_min=")

        assert "d-null" in ids, "an empty filter value must not filter anything out"
