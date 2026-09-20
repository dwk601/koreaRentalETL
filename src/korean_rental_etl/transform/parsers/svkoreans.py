"""SVKoreans parser.

The svkoreans.com community board uses gnuboard5 with a Bootstrap 4 theme.
Detail pages have these article sections:
  - h1#bo_v_title — listing title
  - section#bo_v_info time[datetime] — ISO posted date
  - section#bo_v_con — Korean+English description blob
  - section#bo_v_atc — small unnamed <table> with labelled meta fields
    (가격, 지역/위치, 전화번호, 이메일, 마감일).

Detail URLs look like https://svkoreans.com/rent_housing/<id>?page=<N> where
<id> is the listing id and <N> is the list-page that surfaced it.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from korean_rental_etl.transform.parsers._common import (
    compute_content_hash,
    extract_body_text,
    extract_dwelling_features,
    extract_price_fallback,
    extract_text,
)
from korean_rental_etl.transform.parsers.base_parser import BaseParser


def _parse_meta_table(container: Tag | None) -> dict[str, str]:
    """Parse the small unnamed <table> in #bo_v_atc into a {label: value} dict.

    Expected structure per row:
      <tr><td><span>label</span></td><td><span class="na-bar"></span> value</td></tr>
    """
    meta: dict[str, str] = {}
    if not container:
        return meta
    for table in container.find_all("table"):
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 2:
                continue
            label = extract_text(cells[0])
            if not isinstance(label, str):
                continue
            # Value cell starts with a <span class="na-bar"></span> separator;
            # strip it before reading the text.
            value_cell = cells[1]
            for sep in value_cell.find_all("span", class_="na-bar"):
                sep.extract()
            value = extract_text(value_cell)
            if label and isinstance(value, str):
                meta[label] = value
    return meta


def _extract_description(content_el: Tag | None) -> str:
    """Return only the listing description, preserving p/br/div boundaries."""
    if not content_el:
        return ""
    for table in content_el.find_all("table"):
        table.decompose()
    description = content_el.select_one(".view-content") or content_el
    return extract_body_text(description, ["#bo_v_con"]) or extract_body_text(
        description, [".view-content"]
    )


class SVKoreansParser(BaseParser):
    """Parser for svkoreans.com/rent_housing."""

    def __init__(self) -> None:
        super().__init__("svkoreans")

    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        """Parse svkoreans detail page."""
        soup = BeautifulSoup(html, "html.parser")

        # Listing id is the path segment after /rent_housing/, NOT the
        # ?page= query value. e.g. /rent_housing/1634?page=1 -> 1634.
        source_listing_id = ""
        match = re.search(r"/rent_housing/(\d+)", url)
        if match:
            source_listing_id = match.group(1)

        # Title
        title_ko = extract_text(soup.select_one("h1#bo_v_title"))

        # Posted date — prefer the <time datetime="..."> attribute (ISO 8601
        # with offset) over its rendered text.
        raw_posted_at = ""
        time_el = soup.select_one("#bo_v_info time[datetime]")
        if time_el:
            datetime_attr = time_el.get("datetime")
            raw_posted_at = (
                datetime_attr if isinstance(datetime_attr, str) else extract_text(time_el)
            )
        else:
            raw_posted_at = extract_text(soup.select_one("#bo_v_info time"))

        # Body description and structured meta come from different sections.
        body_ko = _extract_description(soup.select_one("#bo_v_con"))
        meta = _parse_meta_table(soup.select_one("#bo_v_atc"))

        raw_price = meta.get("가격", "")
        raw_location = meta.get("지역/위치", "") or meta.get("위치", "")
        property_type_raw = extract_text(soup.select_one("#bo_v header .text-muted"))
        if property_type_raw.endswith("분류"):
            property_type_raw = property_type_raw[: -len("분류")].strip()
        if raw_price == "0":
            raw_price = ""
        if not raw_price:
            raw_price = extract_price_fallback(body_ko)
        features = extract_dwelling_features(f"{title_ko}\n{body_ko}")

        # Compose contact_block from phone + email when present.
        contact_parts = []
        phone = meta.get("전화번호", "")
        email = meta.get("이메일", "")
        if phone:
            contact_parts.append(f"전화: {phone}")
        if email:
            contact_parts.append(f"이메일: {email}")
        contact_block = "\n".join(contact_parts)
        if not contact_block:
            contact_lines = [
                line
                for line in body_ko.splitlines()
                if re.search(
                    r"연락처|전화|phone|tel|\b\d{3}[-.) ]\d{3}[- ]\d{4}\b", line, re.IGNORECASE
                )
            ]
            contact_block = "\n".join(contact_lines)

        return {
            "title_ko": title_ko,
            "body_ko": body_ko,
            "raw_price": raw_price,
            "raw_location": raw_location,
            "explicit_raw_location": raw_location
            if meta.get("지역/위치") or meta.get("위치")
            else None,
            "raw_posted_at": raw_posted_at,
            "contact_block": contact_block,
            "bedrooms": features["bedrooms"],
            "bathrooms": features["bathrooms"],
            "size_sqft": features["size_sqft"],
            "property_type_raw": property_type_raw or None,
            "source_listing_id": source_listing_id,
            "url": url,
            "content_hash": compute_content_hash(html),
        }
