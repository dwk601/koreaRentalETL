"""Shared Korean text parsing helpers."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from bs4 import BeautifulSoup

from korean_rental_etl.extract.raw_writer import compute_content_hash  # noqa: F401
from korean_rental_etl.text_utils import extract_title_bracket, first_body_line  # noqa: F401

__all__ = [
    "compute_content_hash",
    "extract_text",
    "extract_text_first_match",
    "extract_labelled_field",
    "extract_body_text",
    "extract_contact_block",
    "extract_price_fallback",
    "extract_dwelling_features",
    "extract_title_bracket",
    "first_body_line",
    "infer_location",
]


def extract_text_first_match(soup: Any, selectors: list[str]) -> str:
    """Try each selector in order and return the first non-empty extract_text result."""
    if not soup or not selectors:
        return ""
    for selector in selectors:
        element = soup.select_one(selector)
        if element:
            txt = extract_text(element)
            if txt:
                return txt
    return ""


def extract_text(element: Any) -> str:
    """Extract and clean text from an element."""
    if not element:
        return ""
    text = element.get_text(strip=True) if hasattr(element, "get_text") else str(element)
    return " ".join(text.split())


def parse_korean_date(date_str: str) -> str | None:
    """Parse Korean date strings to ISO-8601 UTC.

    Handles: 2024년 5월 1일, 오늘, 어제, 방금 전, ~까지
    """
    if not date_str:
        return None

    date_str = date_str.strip()
    now_utc = datetime.now(UTC)

    # Handle relative dates
    if "오늘" in date_str or "today" in date_str.lower():
        return now_utc.date().isoformat()
    if "어제" in date_str or "yesterday" in date_str.lower():
        return (now_utc - timedelta(days=1)).date().isoformat()
    if "방금" in date_str or "just now" in date_str.lower():
        return now_utc.isoformat()

    # Parse Korean date format: 2024년 5월 1일
    match = re.search(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", date_str)
    if match:
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            return datetime(year, month, day, tzinfo=UTC).isoformat()
        except ValueError:
            return None

    return None


def parse_korean_price(price_str: str) -> dict[str, Any]:
    """Parse Korean price strings.

    Returns: {raw_price_ko, rent_monthly_usd, deposit_usd, lease_type, currency_raw}
    """
    if not price_str:
        return {
            "raw_price_ko": None,
            "rent_monthly_usd": None,
            "deposit_usd": None,
            "lease_type": None,
            "currency_raw": None,
        }

    price_str = price_str.strip()
    result: dict[str, Any] = {
        "raw_price_ko": price_str,
        "rent_monthly_usd": None,
        "deposit_usd": None,
        "lease_type": None,
        "currency_raw": None,
    }

    # Detect lease type
    if "월세" in price_str:
        result["lease_type"] = "monthly_rent"
    elif "보증금" in price_str:
        result["lease_type"] = "deposit"
    elif "전세" in price_str:
        result["lease_type"] = "jeonse"
    elif "단기" in price_str or "short" in price_str.lower():
        result["lease_type"] = "short_term"
    elif "리스" in price_str or "lease" in price_str.lower():
        result["lease_type"] = "lease"

    # Extract numbers (KRW or USD)
    numbers = re.findall(r"[\d,]+", price_str)
    if numbers:
        num = int(numbers[0].replace(",", ""))
        if "$" in price_str or "USD" in price_str.upper():
            result["rent_monthly_usd"] = num
            result["currency_raw"] = "USD"
        else:
            # Assume KRW; rough conversion (1 USD ≈ 1200 KRW)
            result["rent_monthly_usd"] = num // 1200 if num > 10000 else num
            result["currency_raw"] = "KRW"

    return result


def extract_contact_block(element: Any) -> str:
    """Extract contact info block (phone, email, kakao)."""
    if not element:
        return ""
    return extract_text(element)


def extract_labelled_field(text: str, labels: list[str]) -> str:
    """Extract value after a labelled line in Korean body text.

    Scans line-by-line and returns the value after any of the given labels.
    Supports both ASCII colon ':' and full-width colon '：'.

    Args:
        text: Body text to search.
        labels: List of label strings to match (e.g., ['위치', 'Location']).

    Returns:
        The value after the label, or empty string if not found.
    """
    if not text or not labels:
        return ""

    lines = [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        if not line:
            continue
        for label in labels:
            match = re.match(
                rf"^[■□•●▪▶*\-\s]*{re.escape(label)}(?:\s*(?::|：)|\s*$)(.*)$",
                line,
                flags=re.IGNORECASE,
            )
            if not match:
                continue
            value = match.group(1).strip()
            if value:
                return value
            for following in lines[index + 1 :]:
                following = following.strip()
                if not following:
                    continue
                if re.match(r"^[■□•●▪▶*\-\s]*[^:：]{1,20}\s*[:：]", following):
                    break
                return following
    return ""


def extract_body_text(soup: Any, selectors: list[str]) -> str:
    """Extract body text while preserving p/br/div line boundaries."""
    if not soup or not selectors:
        return ""
    for selector in selectors:
        element = soup.select_one(selector)
        if (
            not element
            and selector.startswith("#")
            and getattr(soup, "get", None)
            and soup.get("id") == selector[1:]
        ):
            element = soup
        if not element and selector.startswith(".") and getattr(soup, "get", None):
            classes = soup.get("class", [])
            if selector[1:] in classes:
                element = soup
        if not element:
            continue
        clone = BeautifulSoup(str(element), "html.parser")
        for br in clone.find_all("br"):
            br.replace_with("\n")
        for block in clone.find_all(["p", "div"]):
            block.insert_before("\n")
            block.insert_after("\n")
        lines = [" ".join(line.split()) for line in clone.get_text().splitlines()]
        result = "\n".join(line for line in lines if line)
        if result:
            return result
    return ""


def extract_price_fallback(text: str) -> str:
    """Return conservative body lines containing advertised currency amounts."""
    if not text:
        return ""
    rejected = re.compile(
        r"원래|정가|할인|discount|original|promo|promotion|마감|입주일|available|availability",
        re.IGNORECASE,
    )
    currency = re.compile(
        r"(?:[$₩]|\bUSD\b|\bKRW\b|(?<![가-힣])불(?!포함)|(?<![가-힣])달러|(?<![가-힣])원(?!룸))",
        re.IGNORECASE,
    )
    result: list[str] = []
    lines = [" ".join(line.split()) for line in text.splitlines()]
    for index, clean in enumerate(lines):
        if not clean:
            continue
        context = " ".join(lines[max(0, index - 1) : min(len(lines), index + 2)])
        has_amount = re.search(
            r"(?:[$₩]\s*[\d,]+|[\d,]+\s*(?:USD|KRW|불|달러|원)\b|(?:월세|렌트|보증금|디파짓)\s*[:：]?\s*[$₩]?\s*[\d,]+)",
            clean,
            re.IGNORECASE,
        )
        if clean and currency.search(clean) and has_amount and not rejected.search(context):
            result.append(clean)
    return "\n".join(result)


def extract_dwelling_features(text: str) -> dict[str, int | float | None]:
    """Extract unambiguous whole-home counts and interior square footage."""
    if not text:
        return {"bedrooms": None, "bathrooms": None, "size_sqft": None}
    room_offer = re.search(
        r"룸메|roommate|room\s+for\s+rent|rent\s+a\s+room|master\s+room|방\s*렌트|큰\s*방|방\s*하나|방\s*\d+\s*개",
        text,
        re.IGNORECASE,
    )
    bedrooms: int | float | None = None
    bathrooms: int | float | None = None

    def number(raw: str) -> int | float:
        value = float(raw)
        return int(value) if value.is_integer() else value

    if not room_offer:
        patterns = (
            r"(?P<bed>\d+(?:\.\d+)?)\s*(?:베드(?:룸)?|bed(?:room)?s?|br)\s*[/+&,및]\s*"
            r"(?P<bath>\d+(?:\.\d+)?)\s*(?:베스|바스|bath(?:room)?s?|화장실)",
            r"(?P<bed>\d+(?:\.\d+)?)\s*B\s*[/+]\s*(?P<bath>\d+(?:\.\d+)?)\s*B\b",
            r"(?P<bed>\d+(?:\.\d+)?)\s*bedrooms?\s*(?:/|and|&)\s*"
            r"(?P<bath>\d+(?:\.\d+)?)\s*bathrooms?",
        )
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                bedrooms = number(match.group("bed"))
                bathrooms = number(match.group("bath"))
                break
        if bedrooms is None:
            match = re.search(
                r"(\d+(?:\.\d+)?)\s*(?:베드(?:룸)?|bed(?:room)?s?|br)", text, re.IGNORECASE
            )
            if match:
                bedrooms = number(match.group(1))
        if bathrooms is None:
            match = re.search(
                r"(\d+(?:\.\d+)?)\s*(?:베스|바스|bath(?:room)?s?)\b", text, re.IGNORECASE
            )
            if match:
                bathrooms = number(match.group(1))

    size_sqft: int | None = None
    for match in re.finditer(
        r"(?<![\d.])([\d,]+)\s*(?:sq\s*ft|sqft|square\s+feet|sf)\b", text, re.IGNORECASE
    ):
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        if line_end < 0:
            line_end = len(text)
        context = text[line_start:line_end]
        prefix = text[max(line_start, match.start() - 20) : match.start()]
        if re.search(r"대지|lot\s*(?:area|size)?|land", context, re.IGNORECASE):
            continue
        if re.search(r"[$₩]\s*$|\b(?:USD|KRW)\s*$", prefix, re.IGNORECASE):
            continue
        size_sqft = int(match.group(1).replace(",", ""))
        break
    return {"bedrooms": bedrooms, "bathrooms": bathrooms, "size_sqft": size_sqft}


def infer_location(title: str, body: str, labelled: str = "") -> str:
    """Best-effort location string from labelled, title bracket, or body first line.

    Priority:
      1. Explicit '위치:' / 'Location:' value if present.
      2. '[bracket]' tag in title joined with first body line for richer context.
      3. First body line on its own.
      4. Title bracket on its own.

    Args:
        title: Listing title (e.g. 'title_ko').
        body: Listing body (e.g. 'body_ko').
        labelled: Pre-extracted labelled value (from extract_labelled_field), if any.

    Returns:
        A non-empty location string when any signal is available, else ''.
    """
    if labelled:
        return labelled
    bracket = extract_title_bracket(title)
    head = first_body_line(body)
    # If bracket already appears in head, head alone is richer; otherwise combine.
    if bracket and head and bracket not in head:
        return f"{bracket} {head}".strip()
    return head or bracket
