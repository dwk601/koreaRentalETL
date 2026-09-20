"""GTKSA parser."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

from korean_rental_etl.transform.parsers._common import (
    compute_content_hash,
    extract_body_text,
    extract_dwelling_features,
    extract_labelled_field,
    extract_price_fallback,
    extract_text,
    extract_text_first_match,
    infer_location,
)
from korean_rental_etl.transform.parsers.base_parser import BaseParser


class GTKSAParser(BaseParser):
    """Parser for gtksa.net/bbs/board.php?bo_table=rent."""

    def __init__(self) -> None:
        super().__init__("gtksa")

    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        """Parse GTKSA detail page."""
        soup = BeautifulSoup(html, "html.parser")

        # Extract listing ID from wr_id query param
        source_listing_id = ""
        match = re.search(r"wr_id=(\d+)", url)
        if match:
            source_listing_id = match.group(1)

        # Title extraction with fallbacks
        title_selectors = [
            "#bo_v_title .bo_v_tit",
            "#bo_v_tit",
            "#bo_v_atc_title",
            "#hd_h1",
            ".view_title",
        ]
        title_ko = extract_text_first_match(soup, title_selectors)
        if not title_ko:
            t = soup.find("title")
            title_ko = t.get_text(strip=True) if t else ""
        # Strip gnuboard5 ' > 카테고리' suffix
        if " > " in title_ko:
            title_ko = title_ko.split(" > ", 1)[0].strip()
        # Strip ' | GTKSA' suffix
        for sfx in [" | GTKSA"]:
            if title_ko.endswith(sfx):
                title_ko = title_ko[: -len(sfx)].strip()

        # Body extraction with fallbacks
        body_selectors = ["#bo_v_con", "#bo_v_atc #bo_v_con", "#bo_v_atc", ".view_content"]
        body_ko = extract_body_text(soup, body_selectors)
        if not body_ko:
            body_el = soup.find("body")
            body_ko = extract_text(body_el) if body_el else ""

        # Extract labelled fields from body text
        labelled_location = extract_labelled_field(body_ko, ["위치", "주소", "Location"])
        raw_location = infer_location(title_ko, body_ko, labelled_location)
        raw_price = "\n".join(
            [
                extract_labelled_field(body_ko, ["월세"]),
                extract_labelled_field(body_ko, ["보증금"]),
                extract_labelled_field(body_ko, ["전세"]),
                extract_labelled_field(body_ko, ["Rent"]),
            ]
        ).strip()
        raw_price = "\n".join(line for line in raw_price.split("\n") if line)
        if not raw_price:
            raw_price = extract_price_fallback(body_ko)

        raw_posted_at = extract_labelled_field(body_ko, ["작성일", "Posted", "Date"])
        info_date = soup.select_one("#bo_v_info .if_date")
        if info_date:
            raw_posted_at = extract_text(info_date)
            raw_posted_at = re.sub(r"^작성일\s*", "", raw_posted_at).strip()

        features = extract_dwelling_features(f"{title_ko}\n{body_ko}")
        property_type_raw = extract_text_first_match(soup, ["#bo_v_title .bo_v_cate", ".bo_v_cate"])

        # Contact from labelled field
        contact_block = extract_labelled_field(body_ko, ["연락처", "이메일", "카카오", "Contact"])

        return {
            "title_ko": title_ko,
            "body_ko": body_ko,
            "raw_price": raw_price,
            "raw_location": raw_location,
            "explicit_raw_location": labelled_location or None,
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
