"""Radio Korea scraper - rental listings from radiokorea.com."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from korean_rental_etl.extract.base_scraper import BaseScraper
from korean_rental_etl.extract.date_utils import parse_korean_date

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)


def _canonicalize_detail_url(url: str) -> str:
    """Remove the `page` query param so the same listing collapses to one canonical URL."""
    parsed = urlparse(url)
    params = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "page"]
    return urlunparse(parsed._replace(query=urlencode(params)))


class RadiokoreaScraper(BaseScraper):
    """Scraper for radiokorea.com bulletin board (c_realestate / c_realty_rent).

    radiokorea.com currently serves its public list and detail pages over plain
    HTTP requests from the production host. Use the lightweight Fetcher to avoid
    launching a Chromium process for every request; ban detection still catches
    any future 403/429 or challenge response.
    """

    source_name = "radiokorea"
    fetcher_type = "Fetcher"
    _list_url = "https://radiokorea.com/bulletin/bbs/board.php?bo_table=c_realestate"
    max_pages = 3  # Lower cap due to Cloudflare solve cost per page

    # No browser/solver options: static requests are substantially cheaper.
    _fetch_kwargs: dict[str, Any] = {}

    def crawl_list_pages(self) -> Iterator[dict[str, Any]]:
        for page_url in self._paginated_list_urls():
            response = self.fetch_page(page_url, **self._fetch_kwargs)
            selector = response

            # Real rental rows are <li> children of ul.board_list with class != "notice".
            # Each row holds <a class="thumb"> wrapping a <div class="subject"><h3>title</h3></div>.
            page_has_stale = False
            for anchor in selector.css(".board_list li:not(.notice) a.thumb"):
                href = anchor.attrib.get("href", "")
                if not href:
                    continue

                # Title lives inside .subject > h3; fall back to whole anchor text if absent.
                title_node = anchor.css(".subject h3")
                if title_node.getall():
                    title = title_node[0].get_all_text().strip()
                else:
                    title = anchor.get_all_text().strip()
                if not title:
                    continue

                full_url = selector.urljoin(href) if hasattr(selector, "urljoin") else href
                if not full_url.startswith("http"):
                    # Defensive: resolve manually if urljoin unavailable.
                    if href.startswith("/"):
                        full_url = f"https://radiokorea.com{href}"
                    else:
                        full_url = f"https://radiokorea.com/bulletin/bbs/{href.lstrip('./')}"

                full_url = _canonicalize_detail_url(full_url)

                match = re.search(r"wr_id=(\d+)", full_url)
                if not match:
                    continue
                listing_id = match.group(1)

                # Extract list metadata from the same article anchor.
                post_date = None
                date_divs = anchor.css(".date")
                if date_divs:
                    date_text = date_divs[0].get_all_text().strip()
                    post_date = parse_korean_date(date_text)

                # Check if this row is stale
                if post_date and not self._within_cutoff(post_date):
                    page_has_stale = True

                category_nodes = anchor.css(".ca_name")
                location_nodes = anchor.css(".location")
                price_nodes = anchor.css(".price")
                yield self._build_listing(
                    url=full_url,
                    source_listing_id=listing_id,
                    title=title,
                ) | {
                    "post_date": post_date,
                    "post_date_ambiguous": False,
                    "category": category_nodes[0].get_all_text().strip()
                    if category_nodes
                    else None,
                    "location": (
                        self._build_listing(full_url, listing_id, title)["location"]
                        or (location_nodes[0].get_all_text().strip() if location_nodes else "")
                    ),
                    "price": price_nodes[0].get_all_text().strip() if price_nodes else None,
                }

            # Stop pagination if we found a stale row
            if page_has_stale:
                logger.debug("[radiokorea] Stopping pagination: found stale row")
                break

    def fetch_detail(self, url: str) -> dict[str, object]:
        response = self.fetch_page(url, **self._fetch_kwargs)
        return {
            "html": str(response.html_content),
            "status": getattr(response, "status", None) or getattr(response, "status_code", 200),
            "url": url,
        }
