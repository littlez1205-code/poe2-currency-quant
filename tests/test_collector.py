"""Exercise the public CDN protocol without network access."""
from unittest.mock import Mock

import pytest
import requests

from poe2_quant import collector


@pytest.fixture
def cdn(monkeypatch):
    get = Mock()
    delays = []
    monkeypatch.setattr(collector.requests, "get", get)
    monkeypatch.setattr(collector.time, "sleep", delays.append)
    return get, delays


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, "timeout", "bad_json"])
def test_transient_errors_recover(cdn, status):
    get, delays = cdn
    bad = Mock(status_code=status)
    if status == "timeout":
        bad = requests.Timeout()
    elif status == "bad_json":
        bad.status_code = 200
        bad.json.side_effect = ValueError()
    good = Mock(status_code=200)
    good.json.return_value = {"next_change_id": 7200, "markets": []}
    get.side_effect = [bad, good]
    assert collector.fetch_hour_digest(3600) == good.json.return_value
    assert delays == [1.5]
    assert get.call_count == 2


@pytest.mark.parametrize("status", [400, 401, 403])
def test_permanent_failure_is_not_retried(cdn, status):
    get, delays = cdn
    get.return_value.status_code = status
    with pytest.raises(RuntimeError):
        collector.fetch_hour_digest(3600)
    assert get.call_count == 1
    assert not delays


def test_rate_limit_stops_after_three_attempts(cdn):
    get, delays = cdn
    get.return_value.status_code = 429
    with pytest.raises(RuntimeError, match="429"):
        collector.fetch_hour_digest(3600)
    assert get.call_count == 3
    assert delays == [1.5, 3]


def test_unsealed_hour_retried_then_cached(cdn, tmp_path):
    get, _ = cdn
    get.return_value.status_code = 404
    args = dict(hours=1, db_path=tmp_path/"test.sqlite3", now_ts=7600)
    assert collector.sync_hours(**args)["skipped_unsealed"] == 1
    get.return_value.status_code = 200
    get.return_value.json.return_value = {"next_change_id": 3600, "markets": []}
    assert collector.sync_hours(**args)["skipped_unsealed"] == 1
    get.return_value.json.return_value = {"next_change_id": 7200, "markets": []}
    assert collector.sync_hours(**args)["fetched"] == 1
    assert collector.sync_hours(**args)["already_synced"] == 1
    assert get.call_count == 3


@pytest.mark.parametrize("now,expected", [(7199, 0), (7200, 3600), (7501, 3600), (10799, 3600)])
def test_last_completed_hour(now, expected):
    assert collector.latest_closed_hour(now) == expected
