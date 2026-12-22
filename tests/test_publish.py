import json
from unittest.mock import Mock

import pytest

from poe2_quant import publish


def snapshot(hour=7200):
    return dict(generated_at=11000, range={"max_hour_ts": hour}, latest_hour_ts=hour,
                league="Test", bands_12={"pair": {}}, rates_e={"divine": 300, "chaos": 12})


@pytest.mark.parametrize("now,expected", [(10799, 3600), (10800, 7200), (10801, 7200), (14399, 7200)])
def test_hour_boundary(now, expected):
    assert publish.target_hour(now) == expected


@pytest.mark.parametrize("value", [None, {}, [], {"hour": 3600}, {"hour": 10800}, {"hour": "7200"}])
def test_clock_recovers_from_unverified_or_old_status(value):
    assert publish.due(value, 11000)


def test_current_publication_skips_export():
    assert not publish.due({"hour": 7200}, 11000)


@pytest.mark.parametrize("hour", [0, 3600, 7201, 10800, None])
def test_reject_wrong_hour(hour):
    with pytest.raises(ValueError):
        publish.validate(snapshot(hour), 11000)


@pytest.mark.parametrize("bad", [0, -1, None, "12", float("inf"), float("nan")])
def test_reject_bad_rates(bad):
    data = snapshot()
    data["rates_e"]["chaos"] = bad
    with pytest.raises(ValueError):
        publish.validate(data, 11000)


@pytest.mark.parametrize("key,value", [("latest_hour_ts", 3600), ("league", ""), ("bands_12", {})])
def test_reject_partial_bundle(key, value):
    data = snapshot()
    data[key] = value
    with pytest.raises(ValueError):
        publish.validate(data, 11000)


def write(out, data):
    folder = out / "data"
    folder.mkdir(exist_ok=True)
    (folder / "market_snapshot.json").write_text(json.dumps(data))
    (folder / "version.json").write_text(json.dumps(data["generated_at"]))


@pytest.mark.parametrize("event", ["schedule", "push", "workflow_dispatch"])
def test_retry_then_publish(tmp_path, monkeypatch, event):
    monkeypatch.setenv("GITHUB_ACTOR", "user")
    monkeypatch.delenv("MARKET_BACKUP", raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    attempts = iter([RuntimeError("offline"), snapshot(3600), snapshot()])

    def export(**kwargs):
        data = next(attempts)
        if isinstance(data, Exception):
            raise data
        write(kwargs["out_dir"], data)

    delays = []
    result = publish.publish(export, tmp_path, lambda: 11000, delays.append)
    assert delays == [60, 60]
    assert result == dict(hour=7200, generated_at=11000, trigger=event, source="manual" if event == "workflow_dispatch" else event, run_id="123", attempt=3)
    assert json.loads((tmp_path / "data/status.json").read_text()) == result
    assert json.loads((tmp_path / "data/market_snapshot.json").read_text())["publication"] == result


def test_invalid_version_never_publishes(tmp_path):
    write(tmp_path, snapshot())
    (tmp_path / "data/version.json").write_text("9999")
    exporter = Mock()
    delays = []
    with pytest.raises(ValueError):
        publish.publish(exporter, tmp_path, lambda: 11000, delays.append)
    assert exporter.call_count == 3
    assert delays == [60, 60]
    assert not (tmp_path / "data/status.json").exists()


@pytest.mark.parametrize("body,expected", [(b'{"hour":7200}', "false"), (b"not json", "true"), (None, "true")])
def test_workflow_decision(tmp_path, monkeypatch, body, expected):
    import io
    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "sample/repo")
    monkeypatch.setattr(publish.time, "time", lambda: 11000)
    def fetch(url, timeout):
        assert url.startswith("https://sample.github.io/repo/data/status.json?")
        if body is None:
            raise TimeoutError()
        return io.BytesIO(body)
    monkeypatch.setattr(publish, "urlopen", fetch)
    publish.check()
    assert out.read_text().strip() == "due=" + expected


@pytest.mark.parametrize("actor,flag,expected", [
    ("github-actions[bot]", "false", "backup"),
    ("user", "true", "backup"),
    ("user", "false", "manual"),
])
def test_dispatch_source(monkeypatch, actor, flag, expected):
    monkeypatch.setenv("GITHUB_ACTOR", actor)
    monkeypatch.setenv("MARKET_BACKUP", flag)
    assert publish.publication_source("workflow_dispatch") == expected
    assert publish.publication_source("schedule") == "schedule"
    assert publish.publication_source("push") == "push"
