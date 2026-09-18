"""Unit tests for API query construction."""

import pytest

from korean_rental_etl.api.server import BadParameterError, build_listings_query


def test_build_listings_query_maps_filters_to_parameters():
    sql, values = build_listings_query(
        {
            "city": "Irvine",
            "category": "apartment",
            "source": "svkoreans",
            "active": "0",
            "q": "room; DROP TABLE listings",
            "since": "2024-01-02",
            "limit": "10",
            "offset": "5",
        }
    )
    assert values == [
        "Irvine",
        "apartment",
        "svkoreans",
        False,
        "%room; DROP TABLE listings%",
        # date objects are intentionally adapted by psycopg at execution time
        __import__("datetime").date(2024, 1, 2),
        10,
        5,
    ]
    assert "Irvine" not in sql
    assert "DROP TABLE" not in sql
    assert "l.city = %s" in sql
    assert "l.is_active = %s" in sql
    assert "ILIKE %s" in sql


def test_limit_defaults_and_is_clamped():
    sql, values = build_listings_query({})
    assert values[-2:] == [50, 0]
    assert "LIMIT %s OFFSET %s" in sql

    _, values = build_listings_query({"limit": "999"})
    assert values[-2:] == [200, 0]


def test_filters_are_absent_without_params():
    sql, values = build_listings_query({})
    assert values == [True, 50, 0]
    assert "l.is_active = %s" in sql
    assert "l.city = %s" not in sql
    assert "l.category" not in sql
    assert "s.name =" not in sql


def test_bad_since_is_rejected():
    with pytest.raises(BadParameterError, match="since"):
        build_listings_query({"since": "not-a-date"})


def test_user_input_is_never_interpolated():
    malicious = "x' OR 1=1 --"
    sql, values = build_listings_query({"city": malicious, "q": malicious})
    assert malicious not in sql
    assert malicious in values
