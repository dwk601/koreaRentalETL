"""Unit tests for API JSON serialization and connection-string helpers."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from korean_rental_etl.api.server import (
    _api_conninfo,
    _json_value,
    _parse_params,
    _serialize_row,
)


def test_decimal_becomes_a_json_number():
    row = _serialize_row({"rent_monthly_usd": Decimal("1200.50"), "geo_lat": None, "geo_lon": None})
    assert row["rent_monthly_usd"] == 1200.50
    assert isinstance(row["rent_monthly_usd"], float)
    assert json.loads(json.dumps(row))["rent_monthly_usd"] == 1200.50


def test_datetimes_and_dates_become_iso_8601():
    row = _serialize_row(
        {
            "posted_at_utc": datetime(2025, 3, 4, 5, 6, 7, tzinfo=UTC),
            "some_date": date(2025, 3, 4),
            "geo_lat": None,
            "geo_lon": None,
        }
    )
    assert row["posted_at_utc"] == "2025-03-04T05:06:07+00:00"
    assert row["some_date"] == "2025-03-04"


def test_geo_point_is_projected_from_st_y_and_st_x():
    row = _serialize_row(
        {"id": 1, "geo_point": "0101000020E6100000", "geo_lat": 33.68, "geo_lon": -117.82}
    )
    assert row["geo_point"] == {"lat": 33.68, "lon": -117.82}
    # the raw PostGIS value must never leak
    assert "geo_lat" not in row
    assert "geo_lon" not in row
    assert row["geo_point"] != "0101000020E6100000"


@pytest.mark.parametrize(("lat", "lon"), [(None, None), (33.68, None), (None, -117.82)])
def test_geo_point_is_null_when_either_coordinate_is_missing(lat, lon):
    assert _serialize_row({"geo_lat": lat, "geo_lon": lon})["geo_point"] is None


def test_geo_point_accepts_numeric_coordinates():
    row = _serialize_row({"geo_lat": Decimal("33.5"), "geo_lon": Decimal("-117.5")})
    assert row["geo_point"] == {"lat": 33.5, "lon": -117.5}
    json.dumps(row)  # must be JSON-encodable


def test_rows_without_geo_columns_do_not_gain_a_geo_point():
    """WORKER-BUG: audit.etl_runs rows come back with a bogus geo_point key.

    ``_serialize_row`` unconditionally adds ``geo_point``, so ``GET /runs``
    advertises a column that does not exist in ``audit.etl_runs``.
    """
    run_row = {
        "id": 7,
        "task_id": "extract_svkoreans",
        "status": "success",
        "duration_sec": Decimal("1.50"),
        "started_at": datetime(2025, 1, 1, tzinfo=UTC),
        "finished_at": None,
    }
    serialized = _serialize_row(run_row)
    assert serialized["duration_sec"] == 1.5
    assert serialized["started_at"] == "2025-01-01T00:00:00+00:00"
    assert serialized["finished_at"] is None
    assert "geo_point" not in serialized


def test_scalar_passthrough_values_are_untouched():
    assert _json_value("원룸") == "원룸"
    assert _json_value(None) is None
    assert _json_value(True) is True
    assert _json_value(12) == 12


def test_binary_values_are_hex_encoded():
    assert _json_value(b"\x01\x02") == "0102"
    assert _json_value(memoryview(b"\xff")) == "ff"


def test_parse_params_decodes_and_keeps_the_last_value():
    assert _parse_params("city=Irvine&city=LA") == {"city": "LA"}
    assert _parse_params("q=%EC%9B%90%EB%A3%B8") == {"q": "원룸"}
    assert _parse_params("active=") == {"active": ""}
    assert _parse_params("") == {}


def test_api_conninfo_appends_the_read_only_guardrail(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("POSTGRES_HOST", "db.example")
    monkeypatch.setenv("POSTGRES_PORT", "5433")
    monkeypatch.setenv("POSTGRES_DB", "korean_rental")
    monkeypatch.setenv("POSTGRES_USER", "etl_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "s3cret")

    conninfo = _api_conninfo()

    assert conninfo.endswith("options='-c default_transaction_read_only=on'")
    # still the ETL credentials, not a separate role
    assert "user=etl_user" in conninfo
    assert "password=s3cret" in conninfo
    assert "host=db.example" in conninfo
    assert conninfo.count("options=") == 1


def test_api_conninfo_requires_a_password(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        _api_conninfo()
