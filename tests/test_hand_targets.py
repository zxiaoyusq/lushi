from types import SimpleNamespace

import pytest

from lushi.config import Config
from lushi.engine import Engine
from lushi.policy import Action
from lushi.state import GameState, Option


def setup_engine():
    state = GameState()
    state.local_id = 1
    state.players = {1: 2, 2: 3}
    state.entity(2).tags["CURRENT_PLAYER"] = "1"
    state.options_valid = True
    state.options = [Option(1, "POWER", 10, targets=[11], has_targets=True)]
    for eid, card_id in ((10, "BE_566"), (11, "EXPENSIVE_CARD")):
        card = state.entity(eid)
        card.card_id = card_id
        card.tags.update(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION", ZONE_POSITION=str(eid-9))
    events = []
    engine = Engine(Config())
    engine.follower.parser.state = state
    engine.follower.poll = lambda: None
    engine.driver = SimpleNamespace(click=lambda point: events.append(("click", point)), move=lambda point: None)
    engine.pause = lambda seconds: None
    engine.layout = SimpleNamespace(anchor=lambda name: (.59, .57),
                                    entity=lambda state, eid: pytest.fail("Hand targets must not use stale fan estimates"))
    return engine, state, events


def test_hand_target_is_verified_after_source_placement_and_clicked_at_verified_hitbox():
    engine, state, events = setup_engine()
    def locate(state, eid):
        events.append(("verify", eid))
        return (.44, .95) if eid == 10 else (.51, .925)
    engine.locate_hand = locate
    engine.execute(state, Action("play", source=10, target=11))
    assert events == [("verify", 10), ("click", (.44, .95)), ("click", (.59, .57)),
                      ("verify", 11), ("click", (.51, .925))]


def test_unverified_battlecry_hand_target_stops_without_blind_target_click():
    engine, state, events = setup_engine()
    def locate(state, eid):
        if eid == 11:
            raise RuntimeError("Cannot verify target card")
        return (.44, .95)
    engine.locate_hand = locate
    with pytest.raises(RuntimeError, match="verify target"):
        engine.execute(state, Action("play", source=10, target=11))
    assert events == [("click", (.44, .95)), ("click", (.59, .57))]
