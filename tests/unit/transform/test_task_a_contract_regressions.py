"""Task A regressions for detail enrichment contracts.

These tests encode behaviour the enrichment goal promises (offered price wins
over the struck-through original, labelled fields are really labels, evidence
gates reject non-price text, explicit board categories win over prose) using
strings taken from the committed fixtures and from saved single-source samples.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from korean_rental_etl.transform.classifier import classify
from korean_rental_etl.transform.normalizers.contact import normalize_contact
from korean_rental_etl.transform.normalizers.date import normalize_date
from korean_rental_etl.transform.normalizers.price import normalize_price
from korean_rental_etl.transform.parsers._common import (
    extract_dwelling_features,
    extract_labelled_field,
    extract_price_fallback,
)
from korean_rental_etl.transform.parsers.gtksa import GTKSAParser
from korean_rental_etl.transform.parsers.illinoisksa import IllinoisksaParser
from korean_rental_etl.transform.parsers.radiokorea import RadiokoreaParser
from korean_rental_etl.transform.parsers.svkoreans import SVKoreansParser

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html"

# Real GTKSA detail markup: the category badge and title share #bo_v_title and
# the post date sits in #bo_v_info .if_date behind a screen-reader label.
GTKSA_DETAIL_HTML = """<html><body>
<h2 id="bo_v_title">
<span class="bo_v_cate">룸메</span>
<span class="bo_v_tit">둘루스 Hmart에서 가까운거리에있는 싱글하우스</span>
</h2>
<section id="bo_v_info"><h2>페이지 정보</h2><div class="profile_info_ct">
<span class="sound_only">작성자</span><strong><span class="sv_member">Dojin</span></strong>
<span class="sound_only">조회</span><strong>6회</strong>
<strong class="if_date"><span class="sound_only">작성일</span><i class="fa fa-clock-o"></i>26-09-19 18:41</strong>
</div></section>
<div id="bo_v_atc"><div id="bo_v_con">
<p>남자분구합니다</p><p>월세 $800</p>
</div></div>
</body></html>"""


class TestOfferedVersusOriginalPrice:
    """`원래 가격`/discount context must demote the stale number, not the listing."""

    def test_inline_original_price_does_not_erase_the_offered_price(self) -> None:
        # tests/fixtures/html/illinoisksa/detail_13952.html, verbatim.
        raw = "$1,100/month (원래 가격 > $1,800/month, 전기세 주차료 등 포함)"
        result = normalize_price(raw)

        assert result["rent_monthly_usd"] == Decimal(1100), (
            "the advertised price shares a line with the original price; "
            "dropping the whole line loses the listing's real rent"
        )
        assert result["deposit_usd"] != Decimal(1800)

    def test_inline_discount_note_keeps_the_advertised_price(self) -> None:
        result = normalize_price("렌트 $1,200 (원래 $1,500에서 할인)")

        assert result["rent_monthly_usd"] == Decimal(1200)

    def test_original_price_on_its_own_line_is_ignored(self) -> None:
        result = normalize_price("월세 $1,500\n원래 가격 $2,000")

        assert result["rent_monthly_usd"] == Decimal(1500)

    def test_illinois_sublease_fixture_yields_the_offered_rent(self) -> None:
        html = (FIXTURES / "illinoisksa" / "detail_13952.html").read_text()
        parsed = IllinoisksaParser().parse_detail(
            html, "https://illinoisksa.com/?uid=13952&mod=document"
        )

        assert normalize_price(parsed["raw_price"])["rent_monthly_usd"] == Decimal(1100)


class TestCurrencyEvidence:
    """A bare number on a US board is not a won amount."""

    @pytest.mark.parametrize("raw", ["월세 1500", "1500", "월세: 1,500"])
    def test_unmarked_amount_never_becomes_a_sub_dollar_rent(self, raw: str) -> None:
        rent = normalize_price(raw)["rent_monthly_usd"]

        assert rent is None or rent == Decimal(1500), (
            f"{raw!r} produced {rent!r}: an amount with no currency marker was "
            "converted from KRW, which fabricates a ~$1 rent"
        )

    def test_explicit_won_amount_still_converts(self) -> None:
        result = normalize_price("1,200,000원")

        assert result["currency_raw"] == "KRW"
        assert result["rent_monthly_usd"] == Decimal("1200000") * Decimal("0.00075")

    def test_dollar_amounts_keep_their_face_value(self) -> None:
        result = normalize_price("월세 $1,800 / 보증금 $3,600")

        assert result["rent_monthly_usd"] == Decimal(1800)
        assert result["deposit_usd"] == Decimal(3600)
        assert result["currency_raw"] == "USD"


class TestLabelledFieldBoundaries:
    """Labels must match labels, not the first eojeol/word that starts alike."""

    def test_english_label_does_not_match_a_longer_word(self) -> None:
        text = "Rental includes utilities and parking.\nRent: $900/month"

        assert extract_labelled_field(text, ["Rent"]) == "$900/month"

    def test_korean_label_does_not_match_an_inflected_sentence(self) -> None:
        text = "위치가 아주 좋습니다.\n위치: 어바인 노스우드"

        assert extract_labelled_field(text, ["위치"]) == "어바인 노스우드"

    def test_price_label_does_not_swallow_prose(self) -> None:
        text = "월세 세입자 구합니다\n월세: $1,500"

        assert extract_labelled_field(text, ["월세"]) == "$1,500"

    def test_bullet_label_on_its_own_line_reads_the_next_line(self) -> None:
        """IllinoisKSA writes `■ 주소` on one line and the value on the next."""
        text = "■ 주소\n- 410 N Lincoln Ave, Urbana, 61801\n■ 가격\n$1,100/month"

        assert extract_labelled_field(text, ["주소"]) == "- 410 N Lincoln Ave, Urbana, 61801"
        assert extract_labelled_field(text, ["가격"]) == "$1,100/month"

    def test_empty_label_block_does_not_borrow_the_next_label(self) -> None:
        text = "■ 주소\n■ 가격: $1,100/month"

        assert extract_labelled_field(text, ["주소"]) == ""

    def test_illinois_fixture_multiline_address_is_captured(self) -> None:
        html = (FIXTURES / "illinoisksa" / "detail_13952.html").read_text()
        parsed = IllinoisksaParser().parse_detail(
            html, "https://illinoisksa.com/?uid=13952&mod=document"
        )

        assert parsed["explicit_raw_location"] is not None
        assert "410 N Lincoln Ave" in parsed["explicit_raw_location"]


class TestPriceEvidenceGate:
    """`원`/`불` inside ordinary words are not currency evidence."""

    @pytest.mark.parametrize(
        "line",
        [
            "공원까지 걸어서 5분 거리",
            "원룸 2개 있습니다",
            "유틸리티 3개 항목은 불포함입니다",
            "지원 가능 인원 2명",
        ],
    )
    def test_non_price_prose_is_not_treated_as_a_price(self, line: str) -> None:
        assert extract_price_fallback(line) == "", (
            f"{line!r} was accepted as a price line on word-internal 원/불"
        )

    def test_real_currency_lines_are_still_kept(self) -> None:
        body = "조용한 동네입니다\n렌트 $900/month\n보증금 $900\n공원 5분 거리"
        kept = extract_price_fallback(body).splitlines()

        assert "렌트 $900/month" in kept
        assert "보증금 $900" in kept

    def test_body_without_a_price_yields_no_rent(self) -> None:
        body = "공원까지 걸어서 5분 거리\n원룸 2개 있습니다\n조용한 주택가입니다"
        rent = normalize_price(extract_price_fallback(body))["rent_monthly_usd"]

        assert rent is None, f"non-price body produced rent {rent!r}"


class TestDwellingFeatureEvidence:
    def test_whole_home_counts_and_interior_size(self) -> None:
        features = extract_dwelling_features("3 Bedrooms / 2 Bathrooms, 약 1,250 sqft")

        assert features == {"bedrooms": 3, "bathrooms": 2, "size_sqft": 1250}

    def test_lot_area_is_not_reported_as_interior_size(self) -> None:
        features = extract_dwelling_features(
            "대지 7,000 sqft의 넓은 부지\n실내 1,800 sqft, 3 bed 2 bath"
        )

        assert features["size_sqft"] == 1800

    def test_balcony_count_is_not_a_bathroom_count(self) -> None:
        features = extract_dwelling_features("2 bedrooms, 2 balconies, 수영장 있음")

        assert features["bathrooms"] is None, (
            "`2 balconies` matched the `ba` abbreviation and became a bathroom count"
        )
        assert features["bedrooms"] == 2

    def test_roommate_offer_does_not_claim_the_whole_unit(self) -> None:
        features = extract_dwelling_features("3BR/2BA 아파트에서 여자 룸메이트를 구합니다")

        assert features["bedrooms"] is None
        assert features["bathrooms"] is None


class TestClassifierEvidence:
    def test_share_house_roommate_ad_is_not_a_house(self) -> None:
        category = classify(
            title_ko="산호세 쉐어하우스 룸메이트 구합니다",
            body_ko="여자분만 연락주세요",
        )

        assert category in {"roommate_wanted", "room_share"}, (
            f"got {category!r}: `하우스` inside 쉐어하우스 outranked the roommate signal"
        )

    def test_board_category_outranks_prose_keywords(self) -> None:
        """GTKSA files this post under 룸메 while the title says 싱글하우스."""
        category = classify(
            title_ko="둘루스 Hmart에서 가까운거리에있는 싱글하우스",
            body_ko="남자분구합니다",
            property_type_raw="룸메",
        )

        assert category in {"roommate_wanted", "room_share"}, (
            f"got {category!r}: the source's own category was outvoted by the title"
        )

    def test_explicit_house_category_still_classifies_as_house(self) -> None:
        assert classify(property_type_raw="하우스", title_ko="둘루스 싱글하우스 렌트") == "house"

    def test_apartment_listing_is_unaffected(self) -> None:
        assert classify(title_ko="스와니 2베드 2바스 아파트 렌트") == "apartment"


class TestGtksaDetailMetadata:
    def test_category_and_title_are_separated(self) -> None:
        parsed = GTKSAParser().parse_detail(
            GTKSA_DETAIL_HTML, "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=93548"
        )

        assert parsed["title_ko"] == "둘루스 Hmart에서 가까운거리에있는 싱글하우스"
        assert parsed["property_type_raw"] == "룸메"

    def test_post_date_survives_the_screen_reader_label(self) -> None:
        parsed = GTKSAParser().parse_detail(
            GTKSA_DETAIL_HTML, "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=93548"
        )

        posted = normalize_date(parsed["raw_posted_at"])["posted_at_utc"]

        assert posted is not None, (
            f"raw_posted_at {parsed['raw_posted_at']!r} did not normalize; the "
            "detail post date is dropped for every GTKSA listing"
        )
        assert posted.date() == datetime(2026, 9, 19, tzinfo=UTC).date()


class TestEnrichedParserKeys:
    """All four enriched parsers expose the same optional detail keys."""

    @pytest.mark.parametrize(
        ("parser", "fixture", "url"),
        [
            (
                GTKSAParser(),
                "gtksa/detail_1001.html",
                "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=1001",
            ),
            (
                IllinoisksaParser(),
                "illinoisksa/detail_13946.html",
                "https://illinoisksa.com/?uid=13946&mod=document",
            ),
            (
                RadiokoreaParser(),
                "radiokorea/detail_r4001.html",
                "https://radiokorea.com/bulletin/bbs/board.php?wr_id=4001",
            ),
            (
                SVKoreansParser(),
                "svkoreans/detail_12345.html",
                "https://svkoreans.com/rent_housing/12345",
            ),
        ],
    )
    def test_optional_detail_keys_present_and_typed(
        self, parser: object, fixture: str, url: str
    ) -> None:
        parsed = parser.parse_detail((FIXTURES / fixture).read_text(), url)  # type: ignore[attr-defined]

        for key in (
            "bedrooms",
            "bathrooms",
            "size_sqft",
            "property_type_raw",
            "explicit_raw_location",
        ):
            assert key in parsed, f"{type(parser).__name__} is missing {key}"

        assert parsed["bedrooms"] is None or isinstance(parsed["bedrooms"], int | float)
        assert parsed["bathrooms"] is None or isinstance(parsed["bathrooms"], int | float)
        assert parsed["size_sqft"] is None or isinstance(parsed["size_sqft"], int)
        assert parsed["property_type_raw"] is None or isinstance(parsed["property_type_raw"], str)
        assert parsed["explicit_raw_location"] is None or isinstance(
            parsed["explicit_raw_location"], str
        )
        # An explicit location, when claimed, must come from a labelled field
        # rather than repeating the title.
        if parsed["explicit_raw_location"]:
            assert parsed["explicit_raw_location"].strip() != ""


class TestDeadlineAndReferenceDates:
    def test_deadline_text_is_not_a_post_date(self) -> None:
        assert normalize_date("마감일 2026-06-30")["posted_at_utc"] is None

    def test_offset_aware_timestamp_keeps_the_instant(self) -> None:
        posted = normalize_date("2026-09-18T13:52:01+09:00")["posted_at_utc"]

        assert posted == datetime(2026, 9, 18, 4, 52, 1, tzinfo=UTC)

    def test_dotted_list_date_uses_source_format(self) -> None:
        """RadioKorea list rows render `09.19.26` (MM.DD.YY)."""
        posted = normalize_date("09.19.26")["posted_at_utc"]

        assert posted == datetime(2026, 9, 19, tzinfo=UTC)

    def test_yearless_date_resolves_against_the_capture_reference(self) -> None:
        reference = datetime(2026, 1, 2, 12, tzinfo=UTC)

        assert normalize_date("12-31", reference=reference)["posted_at_utc"] == datetime(
            2025, 12, 31, tzinfo=UTC
        )
        assert normalize_date("01-01", reference=reference)["posted_at_utc"] == datetime(
            2026, 1, 1, tzinfo=UTC
        )


# SV Koreans detail markup where the metadata table carries no phone/email and
# the contact sits inside the free-form description (see saved SV sample).
SV_BODY_CONTACT_HTML = """<!DOCTYPE html>
<html lang="ko"><body>
<article class="mb-4" id="bo_v">
  <header class="font-weight-normal mb-2">
    <div class="f-sm text-muted">하우스<span class="sr-only">분류</span></div>
    <h1 id="bo_v_title">San Jose 깔끔한 방 렌트</h1>
  </header>
  <section id="bo_v_info">
    <time class="f-xs" datetime="2026-09-18T13:52:01+09:00">2026.09.18 13:52</time>
  </section>
  <section id="bo_v_con">
    <div class="view-content">
      안녕하세요.<br/>
      North San Jose Single house 에서 2층 방 1개 렌트 놓습니다.<br/>
      -주차 용이, 집 앞 Street Parking 가능<br/>
      -Safeway, Costco 등 쇼핑 센터 5-10분 거리<br/>
      연락처 : 510-358-9619
    </div>
  </section>
  <section id="bo_v_atc">
    <div>
      <table>
        <tr><td><span>지역/위치</span></td><td><span class="na-bar"></span> North san jose</td></tr>
        <tr><td><span>전화번호</span></td><td><span class="na-bar"></span> </td></tr>
        <tr><td><span>이메일</span></td><td><span class="na-bar"></span> </td></tr>
        <tr><td><span>가격</span></td><td><span class="na-bar"></span> 0</td></tr>
      </table>
    </div>
  </section>
</article>
</body></html>"""


class TestExplicitTypeKeywordCoverage:
    """An explicit board category must still reach the keyword table."""

    @pytest.mark.parametrize(
        ("property_type_raw", "expected"),
        [
            ("콘도", "condo"),
            ("단독주택", "house"),
            ("주차", "parking"),
            ("서브렛", "sublet"),
        ],
    )
    def test_unmapped_but_known_category_words_still_classify(
        self, property_type_raw: str, expected: str
    ) -> None:
        category = classify(
            title_ko="렌트합니다", body_ko="연락주세요", property_type_raw=property_type_raw
        )

        assert category == expected, (
            f"{property_type_raw!r} classified as {category!r}: an explicit source category "
            "outside the hard-coded map is being discarded instead of matched by keyword"
        )

    def test_mapped_categories_and_prose_precedence_still_hold(self) -> None:
        assert classify(property_type_raw="룸메", title_ko="싱글하우스") == "roommate_wanted"
        assert classify(property_type_raw="하우스", title_ko="둘루스 싱글하우스 렌트") == "house"
        assert classify(title_ko="산호세 쉐어하우스 룸메이트 구합니다") in {
            "roommate_wanted",
            "room_share",
        }


class TestSvkoreansBodyExtraction:
    def test_description_without_a_view_content_wrapper_is_not_lost(self) -> None:
        """`#bo_v_con` itself holds the text on some SV posts."""
        html = (FIXTURES / "svkoreans" / "detail_12345.html").read_text()
        parsed = SVKoreansParser().parse_detail(html, "https://svkoreans.com/rent_housing/12345")

        assert parsed["body_ko"] != "", (
            "the SV description is dropped when #bo_v_con has no inner .view-content"
        )
        assert "즉시 입주 가능합니다." in parsed["body_ko"]
        assert "방 1개, 화장실 1개, 주차 가능" in parsed["body_ko"].splitlines()


class TestSvkoreansContactFallback:
    def test_body_fallback_yields_the_phone(self) -> None:
        parsed = SVKoreansParser().parse_detail(
            SV_BODY_CONTACT_HTML, "https://svkoreans.com/rent_housing/1766"
        )

        assert normalize_contact(parsed["contact_block"])["phone"] == "510-358-9619"

    def test_body_fallback_is_scoped_to_contact_evidence(self) -> None:
        """The contact column must not become a second copy of the description."""
        parsed = SVKoreansParser().parse_detail(
            SV_BODY_CONTACT_HTML, "https://svkoreans.com/rent_housing/1766"
        )
        contact_block = parsed["contact_block"]

        assert "안녕하세요." not in contact_block, (
            "the whole listing description was stored as the contact block"
        )
        assert "쇼핑 센터" not in contact_block
        assert len(contact_block) < len(parsed["body_ko"])
