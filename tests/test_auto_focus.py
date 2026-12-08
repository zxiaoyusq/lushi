"""Focus recovery uses only the guarded activate API, never game clicks."""
from types import SimpleNamespace

import pytest

from lushi.config import Config
from lushi.driver import EmergencyStop, FOREGROUND_PAUSE
from lushi.engine import Engine
from lushi.licensing import LicenseError


def focus_engine(monkeypatch, *, enabled=False, activation_succeeds=False):
    state = {"time": 10.0, "active": False, "activations": [], "checks": [], "stop": False}
    events = []
    e = Engine(Config(auto_focus=enabled), emit=events.append)
    def stopped():
        state["checks"].append("stop")
        if state["stop"]:
            raise EmergencyStop("F8")
    def activate():
        state["activations"].append(state["time"])
        state["active"] = activation_succeeds
    e.driver = SimpleNamespace(stopped=stopped, activate=activate, foreground=lambda: state["active"])
    monkeypatch.setattr("lushi.engine.time.monotonic", lambda: state["time"])
    return e, state, events


def test_disabled_focus_recovery_keeps_manual_pause_without_activation(monkeypatch):
    e, state, events = focus_engine(monkeypatch)
    e.handle_foreground_loss()
    assert state["activations"] == []
    assert events[-1]["message"] == FOREGROUND_PAUSE


def test_observation_never_activates_even_when_auto_focus_is_configured(monkeypatch):
    e, state, events = focus_engine(monkeypatch, enabled=True)
    e.handle_foreground_loss(observe=True)
    assert state["activations"] == []
    assert events[-1]["message"] == FOREGROUND_PAUSE


def test_enabled_recovery_activates_without_click_and_resets_failure_count(monkeypatch):
    e, state, events = focus_engine(monkeypatch, enabled=True, activation_succeeds=True)
    e.auto_focus_attempts = 1
    e.handle_foreground_loss()
    assert state["activations"] == [10.0]
    assert state["active"] and e.auto_focus_attempts == 0
    assert state["checks"] == ["stop", "stop"]
    assert "下一轮" in events[-1]["message"]


def test_failed_recovery_is_throttled_and_stops_after_three_attempts(monkeypatch):
    e, state, events = focus_engine(monkeypatch, enabled=True)
    for moment in [10.0, 10.4, 12.9, 13.0, 13.4, 15.9]:
        state["time"] = moment
        e.handle_foreground_loss()
    assert state["activations"] == [10.0, 13.0]
    state["time"] = 16.0
    with pytest.raises(EmergencyStop, match="连续 3 次"):
        e.handle_foreground_loss()
    assert state["activations"] == [10.0, 13.0, 16.0]
    assert e.auto_focus_attempts == 3


def test_f8_prevents_first_recovery_attempt(monkeypatch):
    e, state, _ = focus_engine(monkeypatch, enabled=True)
    state["stop"] = True
    with pytest.raises(EmergencyStop, match="F8"):
        e.handle_foreground_loss()
    assert state["activations"] == [] and e.auto_focus_attempts == 0


def test_f8_during_activation_is_checked_before_resuming(monkeypatch):
    e, state, events = focus_engine(monkeypatch, enabled=True)
    def activate():
        state["activations"].append(state["time"])
        state["active"] = True
        state["stop"] = True
    e.driver.activate = activate
    with pytest.raises(EmergencyStop, match="F8"):
        e.handle_foreground_loss()
    assert not any(event.get("phase") == "准备继续" for event in events)


@pytest.mark.parametrize("error", [LicenseError("授权失效", "LEASE_EXPIRED"), EmergencyStop("炉石窗口已关闭")])
def test_native_activation_guards_propagate_without_retry(monkeypatch, error):
    e, state, _ = focus_engine(monkeypatch, enabled=True)
    def activate():
        state["activations"].append(state["time"])
        raise error
    e.driver.activate = activate
    with pytest.raises(type(error), match=str(error)):
        e.handle_foreground_loss()
    assert state["activations"] == [10.0]
