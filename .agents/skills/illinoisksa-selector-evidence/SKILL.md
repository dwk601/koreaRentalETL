---
name: illinoisksa-selector-evidence
description: Guides repository-specific IllinoisKSA extraction and parsing selector evidence. It applies when changing or diagnosing `uid`/`pageid` URL handling, notice-row filtering, or the IllinoisKSA HTML fixtures. It does not apply to other rental-board sources, generic HTML scraping, or live-site probing unless a fresh selector check is explicitly required.
---

# IllinoisKSA selector evidence

The offline evidence is the committed fixture set under `tests/fixtures/html/illinoisksa/` and the focused scraper/parser tests. The KBoard list uses `tbody > tr`; rows with `.kboard-list-notice` are announcements and must be skipped. Listing links are in `td.kboard-list-title a[href*="mod=document"][href*="uid="]`; the source ID is the numeric `uid` query value. List pagination uses `pageid` with `mod=list`, while detail canonicalization removes `pageid`. Detail pages expose title at `.kboard-title h1`, date at `.detail-attr.detail-date`, and body at `.kboard-content .content-view`; rental/location/contact data is free-form body text rather than a guaranteed metadata table.

The old selector note recorded one live probe, but it is historical evidence, not a promise that the site remains unchanged. Prefer fixtures and tests before any network check.

## Verify

```bash
uv run pytest tests/unit/extract/test_illinoisksa_scraper.py tests/unit/transform/parsers/test_parsers.py -q
```

If the focused tests or fixture evidence do not establish a changed selector, use `verify: TBD — add or refresh an offline fixture/test before relying on it` rather than inventing a selector.
