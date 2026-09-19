"""MAX_RETRIES wiring and removal of the unused concurrent_requests key."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from korean_rental_etl.extract.scraper_factory import ScraperFactory
from korean_rental_etl.extract.source_config import SourceConfig, load_sources

SOURCES_YML = Path(__file__).resolve().parents[3] / "config" / "sources.yml"


def _config() -> SourceConfig:
    return SourceConfig(name="svkoreans", url="https://svkoreans.com")


class TestMaxRetries:
    def test_default_when_env_unset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("MAX_RETRIES", raising=False)
        scraper = ScraperFactory.create(_config(), source_id=1)
        assert scraper._max_retries == 3

    def test_env_var_is_applied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MAX_RETRIES", "5")
        scraper = ScraperFactory.create(_config(), source_id=1)
        assert scraper._max_retries == 5

    def test_retry_budget_is_used_by_fetch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MAX_RETRIES", "2")
        scraper = ScraperFactory.create(_config(), source_id=1)
        monkeypatch.setattr(scraper, "_backoff_base_sec", 0.0)
        calls: list[int] = []

        def boom() -> None:
            calls.append(1)
            raise RuntimeError("nope")

        with pytest.raises(RuntimeError):
            scraper._with_retry(boom)
        assert len(calls) == 2


class TestConcurrentRequestsRemoved:
    def test_model_has_no_field(self) -> None:
        assert "concurrent_requests" not in SourceConfig.model_fields

    def test_yaml_has_no_key(self) -> None:
        raw = yaml.safe_load(SOURCES_YML.read_text())
        for entry in raw["sources"]:
            assert "concurrent_requests" not in entry

    def test_all_yaml_sources_still_load(self) -> None:
        config = load_sources()
        assert [s.name for s in config.sources] == [
            "svkoreans",
            "gtksa",
            "missyusa",
            "ktown_koreadaily",
            "radiokorea",
            "illinoisksa",
            "hanintown",
        ]

    def test_stray_key_is_ignored_not_fatal(self) -> None:
        cfg = SourceConfig.model_validate(
            {"name": "x", "url": "https://x.example.com", "concurrent_requests": 4}
        )
        assert not hasattr(cfg, "concurrent_requests")
