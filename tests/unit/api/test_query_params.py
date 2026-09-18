"""Edge-case unit tests for :func:`build_listings_query`.

These cover the parameter parsing, clamping, and error paths that the
worker's ``test_query.py`` left untested.
"""

from __future__ import annotations

from datetime import date

import pytest

from korean_rental_etl.api.server import BadParameterError, build_listings_query

ORDER_BY = "ORDER BY posted_at_utc DESC NULLS LAST, id DESC"


def _sql(**params: str) -> str:
    sql, _ = build_listings_query(params)
    return sql


def _values(**params: str) -> list:
    _, values = build_listings_query(params)
    return values


def test_placeholder_count_matches_value_count():
    """Every %s placeholder must have exactly one bound value."""
    for params in (
        {},
        {"city": "Irvine"},
        {"city": "Irvine", "category": "room", "source": "svkoreans"},
        {"q": "원룸", "since": "2024-05-06", "limit": "7", "offset": "3"},
        {
            "city": "Irvine",
            "category": "room",
            "source": "svkoreans",
            "active": "0",
            "q": "원룸",
            "since": "2024-05-06",
        },
    ):
        sql, values = build_listings_query(params)
        assert sql.count("%s") == len(values), params


def test_ordering_and_source_join_are_fixed():
    sql = _sql()
    assert ORDER_BY in sql
    assert "JOIN public.sources s ON s.id = l.source_id" in sql
    assert "s.name AS source" in sql


def test_query_never_references_dropped_columns():
    """title_en/body_en/duplicate_count are being dropped by another worker."""
    sql = _sql(city="Irvine", q="room", since="2024-01-01")
    for column in ("title_en", "body_en", "duplicate_count"):
        assert column not in sql


def test_no_canonical_filter_is_applied():
    assert "is_canonical" not in _sql(city="Irvine")


def test_text_search_expression_matches_the_trigram_index():
    """Must match idx_listings_korean_fts (sql/migrations/002_fix_fts_index.sql)."""
    sql = _sql(q="room")
    assert (
        "COALESCE(l.title_ko,'') || ' ' || COALESCE(l.body_ko,'') "
        "|| ' ' || COALESCE(l.address_raw,'') ILIKE %s" in sql
    )


def test_q_is_wrapped_in_wildcards():
    assert _values(q="원룸")[1] == "%원룸%"


@pytest.mark.xfail(
    reason="WORKER-BUG (minor): LIKE metacharacters in q are not escaped, "
    "so q=50% or q=a_b silently behaves as a wildcard search",
    strict=False,
)
def test_like_metacharacters_in_q_are_escaped():
    assert _values(q="50%")[1] == "%50\\%%"


@pytest.mark.parametrize(("raw", "expected"), [("1", True), ("true", True), ("True", True)])
def test_active_truthy_values(raw: str, expected: bool):
    assert _values(active=raw)[0] is expected


@pytest.mark.parametrize("raw", ["0", "false", "False"])
def test_active_falsey_values(raw: str):
    assert _values(active=raw)[0] is False


@pytest.mark.parametrize("raw", ["maybe", "yes", "2", "-1", "TRUE"])
def test_active_rejects_unknown_values(raw: str):
    with pytest.raises(BadParameterError, match="active"):
        build_listings_query({"active": raw})


def test_active_defaults_to_true_when_blank_or_missing():
    assert _values()[0] is True
    assert _values(active="")[0] is True


def test_blank_filters_are_ignored():
    sql, values = build_listings_query({"city": "", "category": "", "source": "", "q": ""})
    assert values == [True, 50, 0]
    assert "l.city" not in sql
    assert "ILIKE" not in sql


@pytest.mark.parametrize("name", ["limit", "offset"])
@pytest.mark.parametrize("raw", ["abc", "1.5", "", " ", "10;DROP", "1e3"])
def test_non_integer_paging_is_rejected(name: str, raw: str):
    if raw == "":
        # blank falls back to the default rather than erroring
        assert build_listings_query({name: raw})[1][-2:] == [50, 0]
        return
    with pytest.raises(BadParameterError, match=name):
        build_listings_query({name: raw})


@pytest.mark.parametrize("name", ["limit", "offset"])
def test_negative_paging_is_rejected(name: str):
    with pytest.raises(BadParameterError, match="must not be negative"):
        build_listings_query({name: "-1"})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0", 0), ("1", 1), ("199", 199), ("200", 200), ("201", 200), ("100000", 200)],
)
def test_limit_clamp_boundaries(raw: str, expected: int):
    assert _values(limit=raw)[-2] == expected


def test_offset_is_not_clamped():
    assert _values(offset="5000")[-1] == 5000


def test_since_is_bound_as_a_date_object():
    values = _values(since="2024-02-29")
    assert values[1] == date(2024, 2, 29)
    assert isinstance(values[1], date)


@pytest.mark.parametrize(
    "raw", ["not-a-date", "2024-13-01", "2024-02-30", "01/02/2024", "2024-01-02T03:04:05Z"]
)
def test_invalid_since_values_are_rejected(raw: str):
    with pytest.raises(BadParameterError, match="since"):
        build_listings_query({"since": raw})


def test_bad_parameter_error_is_a_value_error():
    """Callers may catch either type; keep the relationship intentional."""
    assert issubclass(BadParameterError, ValueError)


@pytest.mark.parametrize(
    "payload",
    [
        "'; DROP TABLE public.listings; --",
        "1 OR 1=1",
        "%' UNION SELECT password FROM users --",
        "\\'; SELECT pg_sleep(10); --",
    ],
)
def test_injection_payloads_stay_out_of_the_sql_text(payload: str):
    sql, values = build_listings_query(
        {"city": payload, "category": payload, "source": payload, "q": payload}
    )
    assert payload not in sql
    assert sql.count("%s") == len(values)
    assert values.count(payload) == 3  # q is wrapped in wildcards
