"""Exercise the alert rules offline, including failed delivery and redaction."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from scripts import telegram_alerts as a

NOW = datetime(2026, 12, 16, 4, 5, tzinfo=UTC)
FRESH = a.read(a.DOCS / "config.json")["freshness"]
OLD = {"regime": "CONFIRMED RANGE", "review": "", "failure": False}


def snapshot(regime="CONFIRMED RANGE"):
    slot = NOW - timedelta(minutes=5)
    return {
        "asof": slot.isoformat(),
        "generated": NOW.isoformat(),
        "close": 100,
        "pack_number": 2,
        "cycle_tide": {"name": "Transitional"},
        "errors": {},
        "progression": [
            {
                "hours": 0,
                "slot": int(slot.timestamp() * 1000),
                "s": {"regime": regime, "valid": True, "status": "Confirmed", "detail": "test"},
                "p": {"name": "Balanced"},
            }
        ],
    }


@pytest.mark.parametrize("label", list(a.TITLES))
def test_transitions_once(label):
    r = snapshot(label)
    prev = {**OLD, "regime": "UNRESOLVED" if label == OLD["regime"] else OLD["regime"]}
    new, lines = a.assess(r, prev, NOW, FRESH)
    assert a.TITLES[label] in lines[0]
    r["pack_number"] += 1
    assert a.assess(r, new, NOW, FRESH) == (new, [])


def test_baseline_and_pressure_quiet():
    r = snapshot()
    assert a.assess(r, {}, NOW, FRESH) == (OLD, [])
    r["progression"][0]["p"]["name"] = "Downside Pressure"
    assert a.assess(r, OLD, NOW, FRESH) == (OLD, [])


def test_zone_escalation_and_reset():
    r = snapshot()
    s = r["progression"][0]["s"]
    s["status"] = "Review due"
    state, notes = a.assess(r, OLD, NOW, FRESH)
    assert "Review due" in notes[0]
    s.update(status="Review required", regime="UNRESOLVED", valid=False)
    state, notes = a.assess(r, state, NOW, FRESH)
    assert "Review required" in notes[0] and state["regime"] == OLD["regime"]
    assert a.assess(r, state, NOW, FRESH) == (state, [])
    assert a.assess(snapshot(), state, NOW, FRESH) == (OLD, [])


def test_overdue_then_recovery():
    when = NOW + timedelta(hours=4, minutes=10)
    r = snapshot("DECLINE DEVELOPING")
    state, notes = a.assess(r, OLD, when, FRESH)
    assert "overdue" in notes[0] and state["regime"] == OLD["regime"]
    assert a.assess(r, state, when, FRESH) == (state, [])
    assert a.assess(snapshot(), state, NOW, FRESH) == (OLD, [])


def test_critical_inputs():
    r = snapshot("REBOUND DEVELOPING")
    r["progression"][0]["p"]["name"] = a.NA
    state, notes = a.assess(r, OLD, NOW, FRESH)
    assert state["failure"] and "System failure" in notes[0]
    assert state["regime"] == OLD["regime"]


def test_test_mode_and_failure_state(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    monkeypatch.setattr(a, "STATE", path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/hud")
    monkeypatch.setenv("ALERT_MODE", "test")
    sent = []
    monkeypatch.setattr(a, "send", sent.append)
    a.main()
    assert len(sent) == 1 and "one-time test" in sent[0] and not path.exists()
    monkeypatch.setenv("ALERT_MODE", "failed")

    def reject(msg):
        raise SystemExit

    monkeypatch.setattr(a, "send", reject)
    with pytest.raises(SystemExit):
        a.main()
    assert not path.exists()
    monkeypatch.setattr(a, "send", sent.append)
    a.main()
    a.main()
    assert len(sent) == 2 and json.loads(path.read_text())["failure"]


def test_redaction(monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "private-test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    class Reject:
        def open(self, url, *args, **kwargs):
            raise ValueError(url)

    monkeypatch.setattr(a.urllib.request, "build_opener", lambda *args: Reject())
    with pytest.raises(SystemExit) as ex:
        a.send("x")
    assert "private-test" not in str(ex.value) + str(capsys.readouterr())
