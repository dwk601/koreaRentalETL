"""CLI `extract --all` must not stop at the first failing source."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from korean_rental_etl.cli.cli import main
from korean_rental_etl.extract.base_scraper import BanDetectedError
from korean_rental_etl.extract.source_config import SourceConfig


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _config(name: str) -> SourceConfig:
    return SourceConfig(name=name, url=f"https://{name}.example.com")


def _invoke(runner: CliRunner, behaviours: dict[str, object], args: list[str] | None = None):
    """Run `extract --all` with one scraper per named source."""

    def create(src_config: SourceConfig, source_id: int) -> MagicMock:
        scraper = MagicMock()
        outcome = behaviours[src_config.name]
        if isinstance(outcome, Exception):
            scraper.extract.side_effect = outcome
        else:
            scraper.extract.return_value = outcome
        return scraper

    with (
        patch("korean_rental_etl.cli.cli.source_registry_errors", return_value=[]),
        patch(
            "korean_rental_etl.extract.source_config.active_sources",
            return_value=[_config(n) for n in behaviours],
        ),
        patch("korean_rental_etl.transform.pipeline.get_source_id_by_name", return_value=1),
        patch(
            "korean_rental_etl.extract.scraper_factory.ScraperFactory.create", side_effect=create
        ),
    ):
        return runner.invoke(main, args or ["extract", "--all"])


class TestExtractSourceIsolation:
    def test_continues_after_a_failing_source(self, runner: CliRunner) -> None:
        result = _invoke(
            runner,
            {
                "svkoreans": RuntimeError("list page blocked"),
                "gtksa": (3, 1),
                "missyusa": (5, 0),
            },
        )

        assert result.exit_code == 1
        # Later sources still ran.
        assert "Extracted 3 listings" in result.output
        assert "Extracted 5 listings" in result.output
        assert "svkoreans" in result.output
        assert "list page blocked" in result.output

    def test_one_line_per_failure(self, runner: CliRunner) -> None:
        result = _invoke(
            runner,
            {
                "svkoreans": BanDetectedError("HTTP 429 detected for svkoreans"),
                "gtksa": RuntimeError("timeout"),
                "missyusa": (1, 0),
            },
        )

        assert result.exit_code == 1
        failure_lines = [line for line in result.output.splitlines() if "✗" in line]
        assert len(failure_lines) == 2
        assert any("svkoreans" in line and "429" in line for line in failure_lines)
        assert any("gtksa" in line and "timeout" in line for line in failure_lines)

    def test_exit_zero_when_all_sources_succeed(self, runner: CliRunner) -> None:
        result = _invoke(runner, {"svkoreans": (2, 0), "gtksa": (0, 0)})

        assert result.exit_code == 0
        assert "✗" not in result.output

    def test_single_source_failure_still_exits_one(self, runner: CliRunner) -> None:
        result = _invoke(
            runner,
            {"svkoreans": RuntimeError("boom")},
            args=["extract", "--all"],
        )

        assert result.exit_code == 1
        assert "boom" in result.output
