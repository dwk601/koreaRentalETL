"""Price normalizer - converts Korean raw price strings to structured USD."""

from __future__ import annotations

import logging
import re
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)

# Exchange rate (approximate, should be configurable)
KRW_TO_USD = Decimal("0.00075")


def normalize_price(raw_price: str) -> dict[str, Any]:
    """Normalize Korean price string into structured fields.

    Handles patterns like:
        - 월세: $1,500 / 월세 $1,500
        - 전세: $30,000
        - 보증금: $3,000
        - 단기: $2,000/month
        - 리스: $500
        - ₩1,000,000 (KRW)

    Returns:
        Dict with rent_monthly_usd, deposit_usd, lease_type, currency_raw, price_raw_ko
    """
    if not raw_price:
        return {
            "rent_monthly_usd": None,
            "deposit_usd": None,
            "lease_type": None,
            "currency_raw": None,
            "price_raw_ko": raw_price,
        }

    rent_monthly: Decimal | None = None
    deposit: Decimal | None = None
    lease_type: str | None = None
    currency_raw = "USD"

    # Remove only stale/original portions; the offered amount may share a line.
    usable_lines: list[str] = []
    for raw_line in raw_price.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(
            r"\([^)]*(?:원래|정가|할인|discount|original|promo|promotion)[^)]*\)",
            "",
            line,
            flags=re.IGNORECASE,
        )
        line = re.split(
            r"(?:원래|정가|할인|discount|original|promo|promotion)",
            line,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if line:
            usable_lines.append(line)
    usable_text = "\n".join(usable_lines)

    # Detect lease type from keywords. A deposit line alone still belongs to a
    # monthly-rent listing unless it is explicitly jeonse.
    lower_text = usable_text.lower()
    if "전세" in usable_text:
        lease_type = "jeonse"
    elif "단기" in usable_text or "서브렛" in usable_text or "sublet" in lower_text:
        lease_type = "short_term"
    elif "리스" in usable_text or "lease" in lower_text:
        lease_type = "lease"
    else:
        lease_type = "monthly"

    # Parse explicit currency evidence only. A bare number is ambiguous on a
    # US board and must not be silently converted as KRW.
    amounts: list[tuple[Decimal, str | None, str]] = []
    for original_line in usable_lines:
        line_parts = re.split(
            r"(?=(?:월세|월\s*렌트|보증금|디파짓|rent|monthly|/month|deposit))",
            original_line,
            flags=re.IGNORECASE,
        )
        for line in line_parts:
            labels: str | None = None
            if re.search(r"보증금|디파짓|deposit", line, re.IGNORECASE):
                labels = "deposit"
            elif re.search(r"월세|월\s*렌트|rent|monthly|/month", line, re.IGNORECASE):
                labels = "rent"

            usd_values = re.findall(
                r"(?:\$|\bUSD\b)\s*([\d,]+(?:\.\d+)?)|"
                r"([\d,]+(?:\.\d+)?)\s*(?:불|달러|USD)\b",
                line,
                re.IGNORECASE,
            )
            krw_values = re.findall(
                r"₩\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*원\b",
                line,
            )
            parsed_values: list[tuple[str, str]] = [
                (value, "USD") for pair in usd_values for value in pair if value
            ]
            parsed_values.extend((value, "KRW") for pair in krw_values for value in pair if value)
            for value, currency in parsed_values:
                parsed = _parse_amount(value)
                if parsed is not None:
                    amounts.append((parsed, labels, currency))

    if amounts and all(currency == "KRW" for _, _, currency in amounts):
        currency_raw = "KRW"
        converted = [(value * KRW_TO_USD, role) for value, role, _ in amounts]
    else:
        currency_raw = "USD"
        converted = [
            (value, role) for value, role, amount_currency in amounts if amount_currency != "KRW"
        ]

    labelled_rent = [value for value, role in converted if role == "rent"]
    labelled_deposit = [value for value, role in converted if role == "deposit"]
    unlabelled = [value for value, role in converted if role is None]
    if labelled_rent:
        rent_monthly = labelled_rent[0]
    if labelled_deposit:
        deposit = labelled_deposit[0]
    if not labelled_rent and not labelled_deposit:
        if len(unlabelled) >= 2:
            rent_monthly, deposit = min(unlabelled), max(unlabelled)
        elif len(unlabelled) == 1:
            if lease_type == "jeonse":
                deposit = unlabelled[0]
            else:
                rent_monthly = unlabelled[0]
    elif not labelled_rent and unlabelled:
        rent_monthly = min(unlabelled)
    elif not labelled_deposit and unlabelled and lease_type != "jeonse":
        deposit = max(unlabelled)

    return {
        "rent_monthly_usd": rent_monthly,
        "deposit_usd": deposit,
        "lease_type": lease_type,
        "currency_raw": currency_raw,
        "price_raw_ko": raw_price,
    }


def _parse_amount(text: str) -> Decimal | None:
    """Parse a numeric amount string to Decimal."""
    try:
        cleaned = text.replace(",", "").replace(" ", "")
        return Decimal(cleaned)
    except Exception:
        return None
