"""Verified WW_393t counters and the real fourth-ticket missed defense."""
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "priest-bottle-defense-state.json").read_text(encoding="utf-8"))
    state = GameState()
    state.local_id = raw["local_id"]
    state.players = {int(pid): eid for pid, eid in raw["players"].items()}
    state.entities = {item["id"]: Entity(**item) for item in raw["entities"]}
    state.options = [Option(**item) for item in raw["options"]]
    state.options_valid = True
    state.options_id = raw["options_id"]
    state.options_version = raw["options_version"]
    return state, Policy(Cards(data=raw["cards"]), strategy="balanced")


def apply_known_bottle(state, policy, action):
    """Counterfactual observed-shape options after one simple damage receipt."""
    source, target = state.entity(action.source), state.entity(action.target)
    assert not policy.mechanic(target, "DEATHRATTLE")
    amount = policy.damage(source, state)
    target.tags["DAMAGE"] = str(target.num("DAMAGE") + amount)
    if target.health <= 0:
        target.tags["ZONE"] = "GRAVEYARD"
    source.tags["ZONE"] = "GRAVEYARD"
    player = state.entity(state.players[state.local_id])
    player.tags["RESOURCES_USED"] = str(player.num("RESOURCES_USED") + 1)
    state.options = [o for o in state.options if o.entity_id != source.id]
    for option in state.options:
        option.targets = [eid for eid in option.targets if state.entity(eid).zone == "PLAY"]
    state.options_id += 1
    state.options_version += 1


def test_real_three_bottles_are_exact_live_values_including_copy(replay):
    state, policy = replay
    assert policy.spell_power(state) == 0
    assert [policy.damage(state.entity(eid), state) for eid in (141, 148, 170)] == [3, 3, 5]
    assert state.entity(148).num("COPIED_FROM_ENTITY_ID") == 141
    state.entity(141).tags["TAG_SCRIPT_DATA_NUM_1"] = "7"
    assert policy.damage(state.entity(148), state) == 3  # Its own live counter, never its parent's current value.


def test_actual_turn25_prefers_known_damage_to_empty_end_turn(replay, monkeypatch):
    state, policy = replay
    with monkeypatch.context() as patch:
        patch.setattr(policy, "_bottled_shadow_damage", lambda *_: 0)
        assert policy.choose(state).kind == "end_turn"
    action = policy.choose(state)
    assert (action.source, action.target, action.option_index) == (141, 54, 3)
    assert action.score == 606 and "消除可见场面致死压力" in action.reason
    # Actual visible pressure 23 -> 17, below our actual 19 health. One card
    # suffices; do not invent a forced two-card requirement for this snapshot.
    apply_known_bottle(state, policy, action)
    next_action = policy.choose(state)
    assert (next_action.source, next_action.target) == (148, 60)
    assert next_action.target in next(o.targets for o in state.options if o.index == next_action.option_index)
    assert next_action.score < 600  # Ordinary follow-up, not a claimed safe deathrattle simulation.


def test_verified_token_can_supply_existing_two_card_defensive_sequence(replay):
    state, policy = replay
    policy.hero(state, 1).tags["DAMAGE"] = "18"  # Explicit counterfactual 12 health, not the real 19.
    first = policy.choose(state)
    assert (first.source, first.target) == (141, 54)
    assert "瓶装影叶→瓶装影叶" in first.reason
    apply_known_bottle(state, policy, first)
    second = policy.choose(state)
    assert (second.source, second.target) == (170, 185)
    assert second.score >= 600
    apply_known_bottle(state, policy, second)
    assert sum(e.num("ATK") for e in policy.board(state, 2)) == 11


@pytest.mark.parametrize("value", [None, "", "0", "-3", "3.0", "3e0", "03", " 3", "+3", "３", "2147483648", 3, True])
def test_missing_or_malformed_live_counter_never_uses_placeholder(value, replay):
    state, policy = replay
    bottle = state.entity(141)
    if value is None:
        bottle.tags.pop("TAG_SCRIPT_DATA_NUM_1")
    else:
        bottle.tags["TAG_SCRIPT_DATA_NUM_1"] = value
    assert policy.damage(bottle, state) == 0


@pytest.mark.parametrize("boundary", ["other_id", "other_type", "other_owner", "not_hand", "alternate_off", "alternate_int", "spellpower"])
def test_dynamic_field_requires_verified_card_and_context(replay, boundary):
    state, policy = replay
    bottle = state.entity(141)
    if boundary == "other_id":
        policy.cards.by_id["UNKNOWN_DYNAMIC"] = {**policy.card(bottle), "id": "UNKNOWN_DYNAMIC"}
        bottle.card_id = "UNKNOWN_DYNAMIC"
    elif boundary == "other_type":
        bottle.tags["CARDTYPE"] = "MINION"
    elif boundary == "other_owner":
        bottle.tags["CONTROLLER"] = "2"
    elif boundary == "not_hand":
        bottle.tags["ZONE"] = "DECK"
    elif boundary == "alternate_off":
        bottle.tags["USE_ALTERNATE_CARD_TEXT"] = "0"
    elif boundary == "alternate_int":
        bottle.tags["USE_ALTERNATE_CARD_TEXT"] = 1
    else:
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION", HEALTH="1", SPELLPOWER="1"))
    assert policy.damage(bottle, state) == 0


def test_missing_dynamic_counter_cannot_fall_back_to_a_static_number(replay):
    state, policy = replay
    for eid in (141, 148, 170):
        state.entity(eid).tags.pop("TAG_SCRIPT_DATA_NUM_1")
    policy.cards.by_id["WW_393t"]["text"] = "对一个敌方随从造成99点伤害。"
    assert policy.damage(state.entity(141), state) == 0
    policy.choose(state)
    assert policy._defensive_damage_plan(state, policy.last_candidates) is None


def test_original_known_end_turn_hand_generation_is_not_a_general_trigger_exception(replay):
    state, policy = replay
    assert policy.choose(state).score >= 600
    policy.cards.by_id["WW_827"]["text"] = "每当你施放一个法术，对所有角色造成5点伤害。"
    policy.choose(state)
    assert policy._defensive_damage_plan(state, policy.last_candidates) is None


def test_defensive_dynamic_damage_still_requires_real_legal_targets(replay):
    state, policy = replay
    for option in state.options:
        if option.entity_id in (141, 148, 170):
            option.targets = [38]  # Cannot remove this 7-health taunt with just one token.
    policy.choose(state)
    # Two spells can remove four attack, but 23-4 remains lethal at 19 health.
    assert policy._defensive_damage_plan(state, policy.last_candidates) is None
