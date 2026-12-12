from types import SimpleNamespace

import pytest

from lushi.config import Config
from lushi.engine import Engine
from lushi.state import GameState


@pytest.fixture
def isolated_engine(tmp_path, monkeypatch):
    inputs = []
    class Driver:
        def __init__(self, *args, **kwargs): pass
        def stopped(self): pass
        def foreground(self): return True
        def activate(self): inputs.append("activate")
        def click(self, *args, **kwargs): inputs.append("click")
    class Cards:
        def __len__(self): return 1
        def enrich(self, state): pass
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    monkeypatch.setattr("lushi.engine.WindowsDriver", Driver)
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    monkeypatch.setattr("lushi.cards.Cards", Cards)
    monkeypatch.setattr("lushi.policy.Policy", lambda *args, **kwargs: None)
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: SimpleNamespace(
        require_valid=lambda: {}, refresh_if_needed=lambda: {}))
    config = Config(backend="windows", mode="arena", arena_ticket_goal=10, arena_task_id="saved-task")
    config.validate = lambda: None
    events = []
    engine = Engine(config, emit=events.append)
    engine.pause = lambda seconds: None
    engine.follower = SimpleNamespace(poll=lambda: None, generation=1,
                                     parser=SimpleNamespace(state=GameState()))
    return engine, inputs, events


def test_read_only_observation_never_opens_ticket_ledger(isolated_engine, monkeypatch):
    engine, inputs, events = isolated_engine
    monkeypatch.setattr("lushi.arena.ArenaController", lambda *args: pytest.fail("must stay read-only"))
    engine.observe = lambda state: engine.stop()
    engine.run(observe=True)
    assert not inputs
    assert not any(event["event"] == "error" for event in events)


def test_completed_ticket_task_stops_before_desktop_input(isolated_engine, monkeypatch):
    engine, inputs, events = isolated_engine
    closed = []
    progress = dict(task_id="saved-task", target=10, confirmed=10, pending=False, completed=True)
    monkeypatch.setattr("lushi.arena.ArenaController", lambda *args: SimpleNamespace(
        goal_active=True, ticket_progress=lambda: progress, close=lambda: closed.append(True)))
    engine.run()
    assert not inputs
    assert closed == [True]
    assert events[-1]["event"] == "finished"
    assert events[-1]["arena_tickets"]["completed"]
    assert events[-1]["phase"] == "已完成"
