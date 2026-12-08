"""Real missed Rush defense and the boundaries of the bounded projection."""
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "hunter-rush-defense-state.json").read_text(encoding="utf-8"))
    state = GameState()
    state.local_id = raw["local_id"]
    state.players = {int(pid): eid for pid, eid in raw["players"].items()}
    state.entities = {item["id"]: Entity(**item) for item in raw["entities"]}
    state.options = [Option(**item) for item in raw["options"]]
    state.options_valid = True
    state.options_id = raw["options_id"]
    state.options_version = raw["options_version"]
    return state, Policy(Cards(data=raw["cards"]), strategy="balanced")


def no_rush_defense(state, policy):
    policy.choose(state)
    assert policy._defensive_rush_plan(state, policy.last_candidates) is None


def test_real_pre_equip_state_deploys_the_existing_four_cost_rush(replay, monkeypatch):
    state, policy = replay
    assert policy.mana(state) == 7
    assert policy.effective_health(policy.hero(state, 1)) == 7
    assert (state.entity(33).num("ATK"), state.entity(33).health, policy.cost(state.entity(33))) == (3, 3, 4)
    with monkeypatch.context() as patch:
        patch.setattr(policy, "_defensive_rush_plan", lambda *_: None)
        old = policy.choose(state)
        assert old.source == 22 and old.score == pytest.approx(23.8)
    before = [(e.id, dict(e.tags)) for e in state.entities.values()]
    chosen = policy.choose(state)
    assert (chosen.kind, chosen.source, chosen.option_index) == ("play", 33, 1)
    assert 600 <= chosen.score < 1000 and "部署后读取实际合法目标重算" in chosen.reason
    assert before == [(e.id, e.tags) for e in state.entities.values()]


def test_after_deploy_only_real_new_options_supply_attacks(replay):
    state, policy = replay
    assert policy.choose(state).source == 33
    # Counterfactual receipt states for the known combat effects, not observed
    # server actions. Ignore beneficial shield/lifesteal/summon outcomes.
    state.entity(33).tags.update(ZONE="PLAY", JUST_PLAYED="1", NUM_TURNS_IN_PLAY="0", EXHAUSTED="0")
    state.entity(state.players[1]).tags["RESOURCES_USED"] = "4"
    state.options = [o for o in state.options if o.entity_id != 33
                     and (state.entity(o.entity_id).zone != "HAND"
                          or policy.cost(state.entity(o.entity_id)) <= policy.mana(state))]
    state.options.append(Option(30, "POWER", 33, targets=[57, 38], has_targets=True))
    attacks = []
    for _ in range(3):
        action = policy.choose(state)
        assert action.kind == "attack"
        assert action.target in next(o.targets for o in state.options if o.index == action.option_index)
        source, target = state.entity(action.source), state.entity(action.target)
        attacks.append((source.id, target.id))
        source.tags["DAMAGE"] = str(source.num("DAMAGE") + target.num("ATK"))
        target.tags["DAMAGE"] = str(target.num("DAMAGE") + source.num("ATK"))
        source.tags.update(EXHAUSTED="1", NUM_ATTACKS_THIS_TURN="1")
        for entity in (source, target):
            if entity.health <= 0:
                entity.tags["ZONE"] = "GRAVEYARD"
        state.options = [o for o in state.options if o.entity_id != source.id]
        for option in state.options:
            option.targets = [eid for eid in option.targets if state.entity(eid).zone == "PLAY"]
        state.options_id += 1
        state.options_version += 1
    assert {pair for pair in attacks} == {(106, 57), (25, 38), (33, 38)}
    assert not policy.board(state, 2)
    assert policy.effective_health(policy.hero(state, 1)) == 7


def test_missing_post_deploy_target_is_not_invented(replay):
    state, policy = replay
    state.entity(33).tags.update(ZONE="PLAY", JUST_PLAYED="1", EXHAUSTED="0")
    state.options = [o for o in state.options if o.entity_id != 33]
    no_rush_defense(state, policy)  # No authoritative attack option for the new body.


@pytest.mark.parametrize("boundary", ["cost", "missing_play", "play_sub", "unoffered_attack",
                                      "immune", "enemy_reborn", "enemy_deathrattle", "secret",
                                      "own_trigger", "random_target", "battlecry", "enemy_weapon",
                                      "enemy_windfury_weapon", "frozen_rush", "full_board", "not_lethal"])
def test_unsupported_or_insufficient_projection_is_not_promoted(replay, boundary):
    state, policy = replay
    if boundary == "cost":
        state.entity(33).tags["COST"] = "8"
    elif boundary == "missing_play":
        state.options = [o for o in state.options if o.entity_id != 33]
    elif boundary == "play_sub":
        next(o for o in state.options if o.entity_id == 33).subs = [Option(0, "POWER", 33)]
    elif boundary == "unoffered_attack":
        next(o for o in state.options if o.entity_id == 25).targets = [57, 66]
    elif boundary in ("immune", "enemy_reborn", "enemy_deathrattle"):
        tag = {"immune": "IMMUNE", "enemy_reborn": "REBORN", "enemy_deathrattle": "DEATHRATTLE"}[boundary]
        state.entity(38).tags[tag] = "1"
    elif boundary == "secret":
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="2", ZONE="SECRET"))
    elif boundary == "own_trigger":
        policy.cards.by_id["CORE_ULD_723"]["text"] = "每当一个随从死亡时，对所有角色造成3点伤害。"
    elif boundary == "random_target":
        policy.cards.by_id["WW_420"]["text"] = "突袭。50%的几率攻击错误的敌人。"
    elif boundary == "battlecry":
        policy.cards.by_id["YOG_506"]["text"] += "战吼：随机变形一个随从。"
    elif boundary == "enemy_weapon":
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="2", ZONE="PLAY", CARDTYPE="WEAPON", ATK="7"))
    elif boundary == "enemy_windfury_weapon":
        state.entities[500] = Entity(500, tags=dict(CONTROLLER="2", ZONE="PLAY", CARDTYPE="WEAPON", ATK="4", WINDFURY="1"))
    elif boundary == "frozen_rush":
        state.entity(33).tags["FROZEN"] = "1"
    elif boundary == "full_board":
        policy.cards.by_id["PLAIN"] = dict(id="PLAIN", type="MINION", text="")
        for eid in range(500, 505):
            state.entities[eid] = Entity(eid, "PLAIN", tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION", ATK="0", HEALTH="1"))
    else:
        policy.hero(state, 1).tags["DAMAGE"] = "18"  # Within old heuristic's margin, but no visible lethal.
    no_rush_defense(state, policy)


def test_shield_consumes_a_separate_attack_before_damage(replay):
    state, policy = replay
    state.entity(38).tags["DIVINE_SHIELD"] = "1"
    # Mummy pops shield; 5 + 3 then removes 7/7, leaving only three incoming.
    assert policy.choose(state).source == 33
    state.entity(38).tags["HEALTH"] = "9"
    no_rush_defense(state, policy)  # Shield plus nine health exceeds available attacks.


def test_no_single_entity_is_reused_as_two_attackers(replay):
    state, policy = replay
    state.entity(33).tags["COST"] = "8"
    state.options.append(Option(40, "POWER", 25, targets=[38], has_targets=True))
    no_rush_defense(state, policy)


def test_immediate_lethal_remains_above_defensive_deployment(replay):
    state, policy = replay
    policy.hero(state, 2).tags.update(HEALTH="5", DAMAGE="0", ARMOR="0")
    action = policy.choose(state)
    assert (action.kind, action.source, action.target) == ("attack", 25, 66)
    assert action.score >= 2000


def test_simple_rush_body_is_supported_without_matching_real_card_id(replay):
    state, policy = replay
    policy.cards.by_id["PLAIN_RUSH"] = dict(id="PLAIN_RUSH", type="MINION", text="突袭。", mechanics=["RUSH"])
    state.entity(33).card_id = "PLAIN_RUSH"
    state.entity(33).tags["DEATHRATTLE"] = "0"
    assert policy.choose(state).source == 33


@pytest.mark.parametrize("card_id", ["TRL_360", "CORE_ICC_071"])
@pytest.mark.parametrize("evidence", ["actual", "renamed", "text_without_tag"])
def test_either_players_unmodeled_weapon_trigger_invalidates_defense(replay, card_id, evidence):
    state, policy = replay
    data = json.loads((Path(__file__).parent / "fixtures" / "weapon-trigger-defense-cards.json").read_text(encoding="utf-8"))
    card = next(c for c in data if c["id"] == card_id)
    if evidence == "renamed":
        card["id"] = "OTHER_WEAPON_WITH_SAME_EFFECT"
    if evidence == "text_without_tag":
        card["mechanics"] = []
    policy.cards.by_id[card["id"]] = card
    own_whip = card_id == "TRL_360"
    weapon = Entity(500, card["id"], tags=dict(CONTROLLER="1" if own_whip else "2",
                    ZONE="PLAY", CARDTYPE="WEAPON", ATK="2" if own_whip else "6",
                    DURABILITY="4", TRIGGER_VISUAL="0" if evidence == "text_without_tag" else "1"))
    state.entities[weapon.id] = weapon
    if own_whip:
        state.entity(33).tags.update(HEALTH="1", DAMAGE="0")  # Dies on deployment to the whip.
    else:
        state.entity(38).tags["DIVINE_SHIELD"] = "1"
        policy.hero(state, 1).tags.update(HEALTH="30", DAMAGE="20")
        # Clearing the shield grows the weapon: 3 + 7 is lethal, not safe 3 + 6.
    no_rush_defense(state, policy)

    # The same visible stats become a valid projection only when the weapon
    # truly has no trigger: reject for the rules, not these two specific IDs.
    card["text"] = ""
    card["mechanics"] = []
    weapon.tags["TRIGGER_VISUAL"] = "0"
    assert policy.choose(state).source == 33
    assert policy._defensive_rush_plan(state, policy.last_candidates) is not None
