"""OCR may outlast MAIN_ACTION; no old snapshot may authorize a new click."""
from copy import deepcopy
from types import SimpleNamespace
import time

import pytest

from lushi.config import Config
from lushi.driver import EmergencyStop
from lushi.engine import CardNotRecognized, Engine
from lushi.licensing import LicenseError
from lushi.policy import Action
from lushi.state import Choice, GameState, Option
from lushi.vision import Scene, TextBox


@pytest.fixture
def live(tmp_path):
    state = GameState()
    state.created = True
    state.local_id = 1
    state.players = {1: 2, 2: 3}
    state.player_names = {1: "Local", 2: "Opponent"}
    state.game_type = "GT_CASUAL"
    state.game.tags.update(TURN="2", STEP="MAIN_ACTION")
    state.entity(2).tags.update(CURRENT_PLAYER="1", RESOURCES="4", RESOURCES_USED="0")
    state.entity(3).tags.update(CURRENT_PLAYER="0")
    for eid in (10, 11):
        state.entity(eid).card_id = f"CARD_{eid}"
        state.entity(eid).name = f"Card {eid}"
        state.entity(eid).tags.update(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION",
                                      ZONE_POSITION=str(eid-9), COST="2", ATK="1", HEALTH="2")
    state.entity(20).tags.update(CONTROLLER="2", ZONE="PLAY", CARDTYPE="MINION", ZONE_POSITION="1")
    state.options = [Option(0, "END_TURN"), Option(1, "POWER", 10)]
    state.options_id, state.options_version = 4, 9
    state.options_valid = True
    state.options_at = time.monotonic()-2
    action = Action("play", source=10, option_index=1, reason="test current play")
    engine = Engine(Config(install_dir=str(tmp_path), mode="casual"))
    engine.follower = SimpleNamespace(generation=3, parser=SimpleNamespace(state=state), poll=lambda: None)
    engine.clicks, engine.events = [], []
    engine.emit_callback = engine.events.append
    engine.driver = SimpleNamespace(click=lambda point, right=False: engine.clicks.append((point, right)), move=lambda point: None)
    engine.layout = SimpleNamespace(anchor=lambda name: (.59, .57), entity=lambda state, eid: (.6, .3))
    engine.pause = lambda seconds: None
    engine.locate_hand = lambda state, eid: (.42, .95)
    engine.read_scene = lambda **kwargs: Scene([TextBox("结束回合", .99, .8, .45)])
    engine.policy = SimpleNamespace(choose=lambda state: action)
    return engine, state, action


def change_context(engine, state, action, change):
    if change == "main_end": state.game.tags["STEP"] = "MAIN_END"
    elif change == "turn": state.game.tags["TURN"] = "3"
    elif change == "opponent": state.entity(2).tags["CURRENT_PLAYER"] = "0"
    elif change == "complete": state.game.tags["STATE"] = "COMPLETE"
    elif change == "generation": engine.follower.generation += 1
    elif change == "game": state.game_number += 1
    elif change == "replaced": engine.follower.parser.state = deepcopy(state)
    elif change == "options_version": state.options_version += 1
    elif change == "options_id": state.options_id += 1
    elif change == "options_invalid": state.options_valid = False
    elif change == "option_error": state.options[1].error = "NOT_ENOUGH_MANA"
    elif change == "option_source": state.options[1].entity_id = 11
    elif change == "option_targets": state.options[1].targets.append(20)
    elif change == "option_sub": state.options[1].subs.append(Option(2, "POWER", 99))
    elif change == "source_zone": state.entity(10).tags["ZONE"] = "PLAY"
    elif change == "source_controller": state.entity(10).tags["CONTROLLER"] = "2"
    elif change == "source_transform": state.entity(10).card_id = "DIFFERENT_CARD"
    elif change == "source_cost": state.entity(10).tags["COST"] = "3"
    elif change == "hand_order": state.entity(11).tags["ZONE_POSITION"] = "0"
    elif change == "hand_draw": state.entity(12).tags.update(CONTROLLER="1", ZONE="HAND", ZONE_POSITION="3")
    elif change == "board_order": state.entity(20).tags["ZONE_POSITION"] = "2"
    elif change == "target_zone": state.entity(20).tags["ZONE"] = "GRAVEYARD"
    elif change == "resources": state.entity(2).tags["RESOURCES_USED"] = "4"
    elif change == "sent": state.sent_action_version += 1
    elif change == "choice": state.choices[1] = Choice(1, "Local", "GENERAL", entities=[90, 91])
    elif change == "action": action.target = 20
    else: raise AssertionError(change)


@pytest.mark.parametrize("recognition_failed", [False, True])
@pytest.mark.parametrize("change", ["main_end", "turn", "opponent", "complete", "generation", "game", "replaced",
    "options_version", "options_id", "options_invalid", "option_error", "option_source", "option_targets", "option_sub",
    "source_zone", "source_controller", "source_transform", "source_cost", "hand_order", "hand_draw", "board_order",
    "target_zone", "resources", "sent", "choice", "action"])
def test_source_ocr_stale_context_never_clicks_blocks_or_sets_pending(live, change, recognition_failed):
    engine, state, action = live
    def locate(*args):
        change_context(engine, state, action, change)
        if recognition_failed:
            raise CardNotRecognized("old frame could not be read")
        return (.42, .95)
    engine.locate_hand = locate
    engine.game_tick(state)
    assert not engine.clicks and not engine.blocked_sources
    assert engine.pending is None and engine.stats["actions"] == 0
    assert any(event.get("outcome") == "stale-action" for event in engine.events)
    assert not any("action" in event for event in engine.events)


def test_source_completion_polls_new_main_end_packet_before_click(live):
    engine, state, action = live
    armed = []
    engine.locate_hand = lambda *args: armed.append(True) or (.42, .95)
    def poll():
        if armed:
            state.game.tags["STEP"] = "MAIN_END"
    engine.follower.poll = poll
    engine.game_tick(state)
    assert not engine.clicks and not engine.blocked_sources and engine.pending is None


@pytest.mark.parametrize("change", ["main_end", "turn", "options_version", "replaced", "generation", "hand_order"])
def test_long_turn_screen_read_is_rechecked_before_policy(live, change):
    engine, state, action = live
    def read(**kwargs):
        change_context(engine, state, action, change)
        return Scene([TextBox("结束回合", .99, .8, .45)])  # Old-looking OCR does not override the log.
    engine.read_scene = read
    engine.policy.choose = lambda state: pytest.fail("stale screen must return before planning")
    engine.game_tick(state)
    assert not engine.clicks and engine.pending is None and not engine.blocked_sources


def test_long_policy_calculation_is_rechecked_before_execution(live):
    engine, state, action = live
    def choose(view):
        state.game.tags["STEP"] = "MAIN_END"
        return Action("end_turn")
    engine.policy.choose = choose
    engine.game_tick(state)
    assert not engine.clicks and engine.pending is None


def test_unchanged_legal_state_executes_and_records_pending(live):
    engine, state, action = live
    engine.game_tick(state)
    assert engine.clicks == [((.42, .95), False), ((.59, .57), False)]
    assert engine.stats["actions"] == 1 and engine.pending["action"] is action
    assert not engine.blocked_sources


def test_stale_result_does_not_permanently_block_stable_next_attempt(live):
    engine, state, action = live
    def locate(*args):
        state.entity(10).tags["COST"] = "3"
        return (.42, .95)
    engine.locate_hand = locate
    engine.game_tick(state)
    assert not engine.clicks and engine.pending is None
    engine.game_tick(state)
    assert len(engine.clicks) == 2 and engine.pending is not None and not engine.blocked_sources


@pytest.mark.parametrize("invalid", ["wrong_index", "target", "sub", "missing_source", "not_owned", "not_hand", "main_end"])
def test_initial_illegal_play_does_not_start_hover(live, invalid):
    engine, state, action = live
    if invalid == "wrong_index": action.option_index = 9
    if invalid == "target": action.target = 20
    if invalid == "sub": action.sub_index = 1
    if invalid == "missing_source": state.entities.pop(10)
    if invalid == "not_owned": state.entity(10).tags["CONTROLLER"] = "2"
    if invalid == "not_hand": state.entity(10).tags["ZONE"] = "DECK"
    if invalid == "main_end": state.game.tags["STEP"] = "MAIN_END"
    engine.locate_hand = lambda *args: pytest.fail("initial invalid action")
    assert engine.execute(state, action) is False
    assert not engine.clicks and not engine.blocked_sources


def test_selected_suboption_and_target_remain_legal(live):
    engine, state, action = live
    state.entity(10).tags["CARDTYPE"] = "SPELL"
    state.options[1].subs = [Option(3, "POWER", 100, targets=[20], has_targets=True)]
    action.sub_index, action.target = 3, 20
    engine.layout.choice = lambda index, count: (.5, .4)
    engine.game_tick(state)
    assert engine.clicks == [((.42, .95), False), ((.6, .3), False), ((.5, .4), False)]
    assert engine.pending is not None


def test_suboption_target_mutation_without_version_change_is_stale(live):
    engine, state, action = live
    state.entity(10).tags["CARDTYPE"] = "SPELL"
    state.options[1].subs = [Option(3, "POWER", 100, targets=[20], has_targets=True)]
    action.sub_index, action.target = 3, 20
    def locate(*args):
        state.options[1].subs[0].targets.clear()
        return (.42, .95)
    engine.locate_hand = locate
    engine.game_tick(state)
    assert not engine.clicks and engine.pending is None


def test_pending_retry_stale_screen_does_not_even_cancel_or_replay(live):
    engine, state, action = live
    engine.pending = dict(action=action, version=state.options_version, game=state.game_number, turn=state.turn,
                          generation=engine.follower.generation,
                          sent_version=state.sent_action_version, confirmed=False, at=time.monotonic()-8, retries=0)
    def read(**kwargs):
        state.game.tags["STEP"] = "MAIN_END"
        return Scene([])
    engine.read_scene = read
    assert engine.check_pending(state)
    assert not engine.clicks and engine.pending is None and not engine.blocked_sources


@pytest.mark.parametrize("error", [EmergencyStop("F8"), LicenseError("lease expired"), RuntimeError("OCR backend failed")])
@pytest.mark.parametrize("stage", ["scene", "source", "poll"])
def test_guard_does_not_swallow_stop_license_or_backend_errors(live, error, stage):
    engine, state, action = live
    def fail(*args, **kwargs): raise error
    if stage == "scene": engine.read_scene = fail
    if stage == "source": engine.locate_hand = fail
    if stage == "poll": engine.follower.poll = fail
    with pytest.raises(type(error), match=str(error)):
        engine.game_tick(state)
    assert not engine.clicks and engine.pending is None and not engine.blocked_sources


def set_old_pending(engine, state, action):
    engine.pending = dict(action=action, version=state.options_version, game=state.game_number,
                          generation=engine.follower.generation, turn=state.turn,
                          sent_version=state.sent_action_version, confirmed=False, at=time.monotonic()-8, retries=0)


def late_receipt(state, action, **changes):
    state.sent_action_version += 1
    state.last_sent_action = dict(matched=True, source=action.source, target=action.target,
                                 kind="POWER", index=action.option_index, sub_index=action.sub_index,
                                 options_id=state.options_id)
    state.last_sent_action.update(changes)


@pytest.mark.parametrize("retries", [0, 1])
def test_late_matching_receipt_during_retry_screen_is_verified_before_pending_clears(live, retries):
    engine, state, action = live
    set_old_pending(engine, state, action)
    engine.pending["retries"] = retries
    old = engine.pending
    def read(**kwargs):
        late_receipt(state, action)
        return Scene([])
    engine.read_scene = read
    assert engine.check_pending(state)
    assert old["confirmed"] and engine.pending is None and not engine.clicks
    assert sum(event.get("message") == "游戏已确认动作" for event in engine.events) == 1
    assert not any(event.get("outcome") == "not-confirmed" for event in engine.events)


@pytest.mark.parametrize("change", [dict(source=11), dict(target=20), dict(index=2), dict(sub_index=2),
                                     dict(kind="END_TURN"), dict(matched=False)])
@pytest.mark.parametrize("retries", [0, 1])
def test_late_mismatched_receipt_during_retry_screen_still_stops(live, change, retries):
    engine, state, action = live
    set_old_pending(engine, state, action)
    engine.pending["retries"] = retries
    def read(**kwargs):
        late_receipt(state, action, **change)
        return Scene([])
    engine.read_scene = read
    with pytest.raises(RuntimeError, match="执行与预期不符"):
        engine.check_pending(state)
    assert not engine.clicks and not engine.pending["confirmed"]
    assert not any(event.get("message") == "游戏已确认动作" for event in engine.events)


@pytest.mark.parametrize("identity_change", ["game", "generation", "replaced_game", "replaced_generation"])
@pytest.mark.parametrize("same_source", [False, True])
def test_cross_game_or_generation_late_receipt_is_not_attributed(live, identity_change, same_source):
    engine, state, action = live
    set_old_pending(engine, state, action)
    old = engine.pending
    def read(**kwargs):
        current = deepcopy(state) if identity_change.startswith("replaced") else state
        if identity_change.endswith("generation"):
            engine.follower.generation += 1
        else:
            current.game_number += 1
        engine.follower.parser.state = current
        late_receipt(current, action, source=action.source if same_source else 11)
        return Scene([])
    engine.read_scene = read
    assert engine.check_pending(state)
    assert engine.pending is None and not old["confirmed"] and not engine.clicks
    assert not any(event.get("message") == "游戏已确认动作" for event in engine.events)


@pytest.mark.parametrize("mismatched", [False, True])
def test_late_receipt_during_retry_source_ocr_is_also_verified_before_discard(live, mismatched):
    engine, state, action = live
    set_old_pending(engine, state, action)
    def locate(*args):
        late_receipt(state, action, source=11 if mismatched else 10)
        return (.42, .95)
    engine.locate_hand = locate
    if mismatched:
        with pytest.raises(RuntimeError, match="执行与预期不符"):
            engine.execute(state, action)
    else:
        assert engine.execute(state, action) is False
        assert engine.pending["confirmed"]
    assert not engine.clicks and not engine.blocked_sources


def test_confirmed_receipt_before_retry_waits_for_options_without_reclick(live):
    engine, state, action = live
    set_old_pending(engine, state, action)
    late_receipt(state, action)
    engine.read_scene = lambda **kwargs: pytest.fail("confirmed action must not retry OCR")
    assert not engine.check_pending(state)
    assert engine.pending["confirmed"] and not engine.clicks
    state.options_version += 1
    assert engine.check_pending(state)
    assert engine.pending is None and not engine.clicks


@pytest.mark.parametrize("change", ["game", "generation", "missing_generation"])
def test_pending_from_different_or_unknown_identity_cannot_claim_existing_receipt(live, change):
    engine, state, action = live
    set_old_pending(engine, state, action)
    old = engine.pending
    late_receipt(state, action, source=11)
    if change == "game": state.game_number += 1
    if change == "generation": engine.follower.generation += 1
    if change == "missing_generation": old.pop("generation")
    engine.read_scene = lambda **kwargs: pytest.fail("different-game pending must be discarded")
    assert engine.check_pending(state)
    assert engine.pending is None and not old["confirmed"] and not engine.clicks
