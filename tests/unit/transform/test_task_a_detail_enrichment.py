"""Focused Task A regressions for detail enrichment and conservative extraction."""

from datetime import UTC, datetime
from pathlib import Path

from korean_rental_etl.transform.classifier import classify
from korean_rental_etl.transform.normalizers.contact import normalize_contact
from korean_rental_etl.transform.normalizers.date import normalize_date
from korean_rental_etl.transform.normalizers.price import normalize_price
from korean_rental_etl.transform.parsers.gtksa import GTKSAParser
from korean_rental_etl.transform.parsers.radiokorea import RadiokoreaParser
from korean_rental_etl.transform.parsers.svkoreans import SVKoreansParser

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html"


def test_gtksa_detail_extracts_category_features_and_compact_prices() -> None:
    html = (FIXTURES / "gtksa" / "detail_1001.html").read_text()
    result = GTKSAParser().parse_detail(
        html, "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=1001"
    )

    assert result["bedrooms"] is None  # roommate offering, not whole-home inventory
    assert result["property_type_raw"] is None
    assert normalize_price(result["raw_price"])["rent_monthly_usd"] == 800


def test_radiokorea_body_scope_and_features() -> None:
    html = (FIXTURES / "radiokorea" / "detail_r4001.html").read_text()
    result = RadiokoreaParser().parse_detail(
        html, "https://radiokorea.com/bulletin/bbs/board.php?wr_id=4001"
    )

    assert result["body_ko"].splitlines()[0] == "[OC] 풀러턴 2베드 콘도 $2,400"
    assert result["bedrooms"] == 2
    assert result["bathrooms"] == 2
    assert result["raw_location"] == "[OC] 풀러턴 2베드 콘도 $2,400"


def test_sv_hidden_category_label_and_empty_price_are_conservative() -> None:
    html = (FIXTURES / "svkoreans" / "detail_12345.html").read_text()
    result = SVKoreansParser().parse_detail(html, "https://svkoreans.com/rent_housing/12345")

    assert result["property_type_raw"] == "아파트"
    assert result["size_sqft"] is None
    assert result["raw_price"] == "월세 $1,500 / 보증금 $3,000"


def test_dates_preserve_offset_and_use_capture_reference() -> None:
    offset = normalize_date("2024-05-01T10:00:00+09:00")["posted_at_utc"]
    assert offset == datetime(2024, 5, 1, 1, tzinfo=UTC)

    reference = datetime(2026, 1, 2, 12, tzinfo=UTC)
    yearless = normalize_date("12-31", reference=reference)["posted_at_utc"]
    assert yearless == datetime(2025, 12, 31, tzinfo=UTC)
    assert normalize_date("마감일 12-31", reference=reference)["posted_at_utc"] is None


def test_currency_followed_by_sf_is_not_interior_size() -> None:
    from korean_rental_etl.transform.parsers._common import extract_dwelling_features

    assert extract_dwelling_features("$2,500\nSF 다운타운")["size_sqft"] is None
    html = (FIXTURES / "svkoreans" / "detail_12347.html").read_text()
    parsed = SVKoreansParser().parse_detail(html, "https://svkoreans.com/rent_housing/12347")
    assert parsed["size_sqft"] is None


def test_multiline_discount_context_is_not_monthly_rent() -> None:
    from korean_rental_etl.transform.parsers._common import extract_price_fallback

    body = "문의하실 때 $100/mon\nDiscount 도 해준다고 하네요."
    assert extract_price_fallback(body) == ""
    html = (FIXTURES / "illinoisksa" / "detail_13946.html").read_text()
    from korean_rental_etl.transform.parsers.illinoisksa import IllinoisksaParser

    parsed = IllinoisksaParser().parse_detail(html, "https://illinoisksa.org/housing/?uid=13946")
    assert parsed["raw_price"] == ""
    assert normalize_price(parsed["raw_price"])["rent_monthly_usd"] is None


def test_price_roles_and_contact_edge_cases() -> None:
    price = normalize_price("700불 디파짓700불")
    assert price["rent_monthly_usd"] == 700
    assert price["deposit_usd"] == 700
    assert normalize_price("원래 $2,000, 할인 $1,500")["rent_monthly_usd"] is None

    contact = normalize_contact("전화: 858) 429-8850 카카오톡: room_id")
    assert contact["phone"] == "858) 429-8850"
    assert contact["kakao_id"] == "room_id"


def test_explicit_property_type_mappings() -> None:
    assert classify(property_type_raw="하우스") == "house"
    assert classify(property_type_raw="룸메") == "roommate_wanted"
    assert classify(property_type_raw="아파트") == "apartment"
    assert classify(property_type_raw="사무실상가") == "commercial_space"
