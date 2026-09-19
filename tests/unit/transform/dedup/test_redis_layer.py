"""Unit tests for Redis seen-URL tracking."""

from unittest.mock import MagicMock, patch

from korean_rental_etl.transform.dedup.redis_layer import _key, mark, seen


def test_key_format() -> None:
    assert _key("svkoreans") == "seen_urls:svkoreans"


@patch("korean_rental_etl.transform.dedup.redis_layer.get_redis_client")
def test_seen(mock_get_redis: MagicMock) -> None:
    client = MagicMock()
    client.sismember.return_value = True
    mock_get_redis.return_value = client
    assert seen("svkoreans", "https://example.com/1") is True
    client.sismember.assert_called_once_with("seen_urls:svkoreans", "https://example.com/1")


@patch("korean_rental_etl.transform.dedup.redis_layer.get_redis_client")
def test_mark(mock_get_redis: MagicMock) -> None:
    client = MagicMock()
    mock_get_redis.return_value = client
    mark("svkoreans", "https://example.com/1")
    client.sadd.assert_called_once_with("seen_urls:svkoreans", "https://example.com/1")
    client.expire.assert_called_once()
