"""The historical 123 -> 124 mismatch remains wrong without a prior coin plan."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from lushi.cards import Cards
from lushi.config import Config
from lushi.engine import CardNotRecognized, Engine
from lushi.policy import Action
from lushi.state import Entity, GameState, Option
from lushi.vision import Scene, TextBox


FIXTURE = Path(__file__).parent / "fixtures" / "mage-ticket8-double-coin-state.json"


@pytest.fixture
def coins(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    state = GameState()
    state.entities = {item["id"]: Entity(**item) for item in data["entities"]}
    state.local_id = data["local_id"]
    state.players = {int(key): value for key, value in data["players"].items()}
    state.options = [Option(**item) for item in data["options"]]
    state.options_id, state.options_version = data["options_id"], data["options_version"]
    state.options_valid = True
    state.options_at = time.monotonic()-2
    state.game_number, state.game_type = 18, "GT_CASUAL"
    action = Action("play", **data["planned"])
    engine = Engine(Config(install_dir=str(tmp_path), mode="casual"))
    engine.cards = Cards(data=data["cards"])
    engine.follower = SimpleNamespace(generation=4, parser=SimpleNamespace(state=state), poll=lambda: None)
    engine.events, engine.clicks = [], []
    engine.emit_callback = engine.events.append
    def click(point, right=False):
        engine.events.append(dict(event="click", point=point))
        engine.clicks.append(point)
    engine.driver = SimpleNamespace(move=lambda point: None, click=click)
    engine.pause = lambda seconds: None
    engine.layout = SimpleNamespace(entity=lambda state, eid: (.5005129, .96), anchor=lambda name: (.59, .57))
    engine.read_scene = lambda **kwargs: Scene([TextBox("幸运币", .99, .54, .74, .12, .05),
                                               TextBox("结束回合", .99, .8, .45)])
    engine.policy = SimpleNamespace(choose=lambda state: action)
    return engine, state, action


def pending_with_plan(engine, state, action, plan):
    engine.pending = dict(action=action, game=state.game_number, generation=engine.follower.generation,
                          version=state.options_version, turn=state.turn, sent_version=0, confirmed=False)
    if plan is not None:
        engine.pending["coin_equivalence"] = plan


def send_other_coin(state, **changes):
    state.sent_action_version = 1
    state.last_sent_action = dict(source=124, target=0, kind="POWER", index=4, sub_index=-1,
                                 options_id=43, options_version=20, matched=True, card_id="TTN_COIN2")
    state.last_sent_action.update(changes)


def test_real_adjacent_internal_coin_pair_has_explicit_entity_option_contract(coins):
    engine, state, action = coins
    plan = engine.equivalent_coin_plan(state, action)
    assert plan == dict(generation=4, game=18, options_id=43, options_version=20,
                        planned_source=123, planned_option_index=3, card_id="TTN_COIN2",
                        allowed=[dict(source=123, option_index=3), dict(source=124, option_index=4)])
    before = deepcopy(plan)
    state.entity(124).tags["COST"] = "1"
    assert plan == before and engine.equivalent_coin_plan(state, action) is None


def test_equivalence_is_logged_before_click_and_carried_into_pending(coins):
    engine, state, action = coins
    engine.game_tick(state)
    assert engine.clicks == [(.5005129, .96), (.59, .57)]
    plan_index = next(i for i, event in enumerate(engine.events) if event.get("message") == "计划使用事先核验的等价幸运币集合")
    assert plan_index < next(i for i, event in enumerate(engine.events) if event["event"] == "click")
    assert engine.pending["coin_equivalence"]["allowed"] == [dict(source=123, option_index=3), dict(source=124, option_index=4)]
    assert engine.pending["action"].source == 123
    assert not any(event.get("entity") == 123 and "画面核对手牌" in event.get("message", "") for event in engine.events)
    action_event = next(event for event in engine.events if "action" in event)
    assert action_event["coin_equivalence"] == engine.pending["coin_equivalence"]


def test_prior_contract_accepts_actual_other_coin_and_records_actual_identity(coins):
    engine, state, action = coins
    pending_with_plan(engine, state, action, engine.equivalent_coin_plan(state, action))
    send_other_coin(state)
    engine.verify_sent(state)
    assert engine.pending["confirmed"] and engine.pending["actual_source"] == 124
    assert engine.pending["action"].source == 123  # Never rewrite the original plan as uniquely correct.
    event = engine.events[-1]
    assert event["outcome"] == "equivalent-copy" and event["source"] == 124
    assert event["planned_source"] == 123 and event["option_index"] == 4


def test_historical_same_name_mismatch_without_prior_contract_still_stops(coins):
    engine, state, action = coins
    pending_with_plan(engine, state, action, None)
    send_other_coin(state)
    with pytest.raises(RuntimeError, match="实体123.*实体124"):
        engine.verify_sent(state)
    assert not engine.pending["confirmed"]


@pytest.mark.parametrize("change", ["card_id", "cost", "creator", "premium", "extra_tag", "missing_id", "wrong_id",
    "missing_cost", "missing_coin_tag", "nonadjacent", "left_edge", "right_edge", "invalid_options", "options_id",
    "illegal_copy", "duplicate_option", "target_option", "sub_option", "selected_target", "selected_sub", "unknown_index",
    "metadata_effect", "metadata_cost", "metadata_type"])
def test_incomplete_or_inequivalent_coin_evidence_is_rejected(coins, change):
    engine, state, action = coins
    second = state.entity(124)
    if change == "card_id": second.card_id = "GAME_005"
    if change == "cost": second.tags["COST"] = "1"
    if change == "creator": second.tags["CREATOR"] = "999"
    if change == "premium": second.tags["PREMIUM"] = "0"
    if change == "extra_tag": second.tags["OUTCAST"] = "1"
    if change == "missing_id": second.tags.pop("ENTITY_ID")
    if change == "wrong_id": second.tags["ENTITY_ID"] = "123"
    if change == "missing_cost": second.tags.pop("COST")
    if change == "missing_coin_tag": second.tags.pop("COIN_CARD")
    if change == "nonadjacent": second.tags["ZONE_POSITION"], state.entity(31).tags["ZONE_POSITION"] = "7", "6"
    if change == "left_edge":
        for eid, pos in ((123, 1), (124, 2), (5, 5), (24, 6)): state.entity(eid).tags["ZONE_POSITION"] = str(pos)
    if change == "right_edge":
        for eid, pos in ((123, 7), (124, 8), (31, 5), (20, 6)): state.entity(eid).tags["ZONE_POSITION"] = str(pos)
    if change == "invalid_options": state.options_valid = False
    if change == "options_id": state.options_id = -1
    option = next(option for option in state.options if option.entity_id == 124)
    if change == "illegal_copy": option.error = "NOT_ENOUGH_MANA"
    if change == "duplicate_option": state.options.append(deepcopy(option))
    if change == "target_option": option.has_targets, option.targets = True, [67]
    if change == "sub_option": option.subs = [Option(0, "POWER", 124)]
    if change == "selected_target": action.target = 67
    if change == "selected_sub": action.sub_index = 0
    if change == "unknown_index": action.option_index = -1
    if change == "metadata_effect": engine.cards.get("TTN_COIN2")["text"] += "抽一张牌。"
    if change == "metadata_cost": engine.cards.get("TTN_COIN2")["cost"] = 1
    if change == "metadata_type": engine.cards.get("TTN_COIN2")["type"] = "MINION"
    assert engine.equivalent_coin_plan(state, action) is None


@pytest.mark.parametrize("tag", ["ATTACHED", "ATTACHED_TO", "TARGET_ENTITY", "LINKED_ENTITY", "CREATOR", "DISPLAYED_CREATOR", "LAST_AFFECTED_BY"])
def test_external_active_entity_link_disables_coin_equivalence(coins, tag):
    engine, state, action = coins
    state.entities[999] = Entity(999, "EXTERNAL", tags={"CARDTYPE": "ENCHANTMENT", "ZONE": "PLAY", tag: "123"})
    assert engine.equivalent_coin_plan(state, action) is None


@pytest.mark.parametrize("change", [dict(source=123), dict(index=3), dict(target=67), dict(sub_index=0),
    dict(kind="END_TURN"), dict(matched=False), dict(options_id=44), dict(options_version=21),
    dict(card_id="GAME_005"), dict(source=999), dict(card_id=None)])
def test_prior_group_does_not_relax_any_unlisted_receipt_field(coins, change):
    engine, state, action = coins
    pending_with_plan(engine, state, action, engine.equivalent_coin_plan(state, action))
    send_other_coin(state, **change)
    with pytest.raises(RuntimeError, match="执行与预期不符"):
        engine.verify_sent(state)
    assert not engine.pending["confirmed"]


@pytest.mark.parametrize("key,value", [("generation", 99), ("game", 99), ("planned_source", 124),
                                     ("planned_option_index", 4), ("options_version", 21), ("card_id", "GAME_005")])
def test_altered_scope_or_plan_cannot_authorize_other_copy(coins, key, value):
    engine, state, action = coins
    plan = engine.equivalent_coin_plan(state, action)
    plan[key] = value
    pending_with_plan(engine, state, action, plan)
    send_other_coin(state)
    with pytest.raises(RuntimeError, match="执行与预期不符"):
        engine.verify_sent(state)


def test_original_coin_can_still_be_confirmed_with_its_own_option(coins):
    engine, state, action = coins
    pending_with_plan(engine, state, action, engine.equivalent_coin_plan(state, action))
    send_other_coin(state, source=123, index=3)
    engine.verify_sent(state)
    assert engine.pending["actual_source"] == 123 and engine.events[-1]["outcome"] == "planned-copy"


def test_duplicate_name_without_explicit_group_is_not_a_unique_hand_identity(coins):
    engine, state, action = coins
    engine.read_scene = lambda **kwargs: pytest.fail("ambiguous identical spell must not begin guessing")
    with pytest.raises(CardNotRecognized, match="同名手牌实体"):
        engine.locate_hand(state, 123)
    assert not engine.clicks


def test_current_coin_group_is_rechecked_before_hover(coins):
    engine, state, action = coins
    plan = engine.equivalent_coin_plan(state, action)
    state.entity(124).tags["COST"] = "1"
    with pytest.raises(CardNotRecognized, match="同名手牌实体"):
        engine.locate_hand(state, 123, plan)


@pytest.mark.parametrize("profile", ["equal", "missing", "distinct"])
def test_other_same_name_minions_require_unique_complete_stats_and_exact_title(coins, profile):
    engine, state, action = coins
    for eid in (123, 124):
        entity = state.entity(eid)
        entity.card_id, entity.name = "MINION", "同名随从"
        entity.tags.update(CARDTYPE="MINION", COST="2", ATK="3", HEALTH="4")
    if profile == "missing": state.entity(124).tags.pop("ATK")
    if profile == "distinct": state.entity(124).tags["ATK"] = "5"
    engine.read_scene = lambda **kwargs: Scene([TextBox("同名随从", .99, .54, .74, .12, .05)])
    engine.verify_hover_stats = lambda scene, wanted, hand: True
    if profile == "distinct":
        assert engine.locate_hand(state, 123) == (.5005129, .96)
    else:
        with pytest.raises(CardNotRecognized, match="同名手牌实体"):
            engine.locate_hand(state, 123)
    assert not engine.clicks


def test_real_double_tendril_is_not_generalized_into_coin_equivalence(coins):
    engine, state, _ = coins
    data = json.loads((FIXTURE.parent / "mage-ticket8-double-tendril-state.json").read_text(encoding="utf-8"))
    state.entities = {item["id"]: Entity(**item) for item in data["entities"]}
    state.local_id = data["local_id"]
    state.players = {int(key): value for key, value in data["players"].items()}
    state.options = [Option(**item) for item in data["options"]]
    planned = data["planned"]
    action = Action("play", source=planned["source"], target=planned["target"],
                    option_index=planned["index"], sub_index=planned["sub_index"])
    assert engine.equivalent_coin_plan(state, action) is None
    engine.read_scene = lambda **kwargs: pytest.fail("identical tendril copies need positional evidence")
    with pytest.raises(CardNotRecognized, match="同名手牌实体"):
        engine.locate_hand(state, 109)
    assert not engine.clicks
