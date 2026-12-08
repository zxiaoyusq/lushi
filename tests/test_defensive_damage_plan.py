"""A real missed two-spell defense, plus boundaries of the limited damage model."""
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "paladin-ticket2-lethal-state.json").read_text(encoding="utf-8"))
    state = GameState()
    state.local_id = raw["local_id"]
    state.players = {int(pid): eid for pid, eid in raw["players"].items()}
    state.entities = {item["id"]: Entity(**item) for item in raw["entities"]}
    state.options = [Option(**item) for item in raw["options"]]
    state.created = True
    state.options_valid = raw["options_valid"]
    state.options_id = raw["options_id"]
    state.options_version = raw["options_version"]
    return state, Policy(Cards(data=raw["cards"]), strategy="balanced")


def assert_no_defensive_priority(policy, state):
    policy.choose(state)
    assert all("消除可见场面致死压力" not in action.reason for action in policy.last_candidates)


def test_real_state_prefers_two_verified_aoes_over_four_mana_body(replay, monkeypatch):
    state, policy = replay
    assert policy.mana(state) == 6
    assert policy.effective_health(policy.hero(state, state.local_id)) == 4
    assert state.entity(83).health == 2 and state.entity(83).num("ATK") == 5
    assert policy.weapon(state, 1) is None
    assert not state.group(1, "SECRET")
    for eid, index in [(43, 2), (35, 4)]:
        assert state.entity(eid).card_id == "BE_153" and policy.cost(state.entity(eid)) == 2
        assert next(o for o in state.options if o.index == index).legal
        assert "抽" not in policy.text(state.entity(eid))
    with monkeypatch.context() as patch:
        patch.setattr(policy, "_defensive_damage_plan", lambda *_: None)
        assert policy.choose(state).source == 48  # Actual old choice: TIME_019.
    action = policy.choose(state)
    assert action.source == 43 and action.option_index == 2 and action.target == 0
    assert "阳炎清算→阳炎清算" in action.reason
    assert 600 <= action.score < 1000


def test_after_first_aoe_replans_second_from_remaining_hand(replay):
    state, policy = replay
    assert policy.choose(state).source == 43
    # Counterfactual next state for this exact effect, not an actual server
    # receipt: the old client spent four mana on TIME_019 before its only AOE.
    state.entity(state.players[2]).tags["RESOURCES_USED"] = "2"
    state.entity(43).tags["ZONE"] = "GRAVEYARD"
    state.entity(14).tags["ZONE"] = "GRAVEYARD"
    state.entity(83).tags["DAMAGE"] = "3"
    state.entity(64).tags["ARMOR"] = "14"  # BE_572's observed armor-only deathrattle.
    state.options = [o for o in state.options if o.entity_id not in (43, 14)]
    for index, option in enumerate(state.options):
        option.index = index
    state.options_version += 1
    state.options_id += 1
    action = policy.choose(state)
    assert action.source == 35 and action.target == 0
    assert "消除可见场面致死压力" in action.reason


def test_pair_must_fit_current_mana(replay):
    state, policy = replay
    state.entity(state.players[2]).tags["RESOURCES_USED"] = "3"
    assert_no_defensive_priority(policy, state)


def test_same_card_entity_cannot_supply_both_spells(replay):
    state, policy = replay
    state.entity(35).tags["ZONE"] = "DECK"
    state.options = [o for o in state.options if o.entity_id != 35]
    state.options.append(Option(30, "POWER", 43))  # A duplicate main option is not another card.
    assert_no_defensive_priority(policy, state)


def test_directed_damage_cannot_use_an_unoffered_target(replay):
    state, policy = replay
    policy.cards.by_id["BE_153"]["text"] = "造成1点伤害。"
    for option in state.options:
        if option.entity_id in (43, 35):
            option.has_targets = True
            option.targets = [14]  # The actual lethal threat 83 is not targetable.
    assert_no_defensive_priority(policy, state)


def test_plain_directed_damage_uses_real_legal_targets_without_card_id_special_case(replay):
    state, policy = replay
    policy.cards.by_id["BE_153"]["text"] = "对一个敌方随从造成1点伤害。"
    for option in state.options:
        if option.entity_id in (43, 35):
            option.has_targets = True
            option.targets = [83]
    chosen = policy.choose(state)
    assert chosen.source == 43 and chosen.target == 83 and chosen.score >= 600


def test_divine_shield_is_removed_before_second_spell_deals_damage(replay):
    state, policy = replay
    state.entity(83).tags.update(DAMAGE="3", DIVINE_SHIELD="1")
    chosen = policy.choose(state)
    assert chosen.source == 43 and "阳炎清算→阳炎清算" in chosen.reason
    state.entity(83).tags["DAMAGE"] = "2"  # Shield plus two health needs three one-damage spells.
    assert_no_defensive_priority(policy, state)


@pytest.mark.parametrize("boundary", ["immune", "reborn", "deathrattle", "secret", "trigger", "draw", "enemy_weapon"])
def test_uncertain_or_insufficient_damage_does_not_claim_a_defense(replay, boundary):
    state, policy = replay
    if boundary == "immune":
        state.entity(83).tags["IMMUNE"] = "1"
    elif boundary == "reborn":
        state.entity(83).tags["REBORN"] = "1"
    elif boundary == "deathrattle":
        policy.cards.by_id["BE_572"]["text"] = "亡语：召唤两个5/5的随从。"
    elif boundary == "secret":
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="1", ZONE="SECRET", CARDTYPE="SPELL"))
    elif boundary == "trigger":
        state.entity(49).tags["TRIGGER_VISUAL"] = "1"
    elif boundary == "draw":
        policy.cards.by_id["BE_153"]["text"] += "抽一张牌。"
    elif boundary == "enemy_weapon":
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="WEAPON", ATK="4"))
    assert_no_defensive_priority(policy, state)


def test_immediate_lethal_still_beats_defensive_pair(replay):
    state, policy = replay
    policy.cards.by_id["plain_lethal"] = dict(id="plain_lethal", type="SPELL", text="造成40点伤害。")
    state.entities[500] = Entity(500, "plain_lethal", tags=dict(CONTROLLER="2", ZONE="HAND", CARDTYPE="SPELL", COST="2"))
    state.options.append(Option(30, "POWER", 500, targets=[64], has_targets=True))
    action = policy.choose(state)
    assert action.source == 500 and action.target == 64 and action.score >= 1000
