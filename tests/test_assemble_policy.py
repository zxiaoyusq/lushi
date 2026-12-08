"""Four real Assemble parts, and the authoritative 99 -> output95 result."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Choice, Entity, GameState, PowerParser


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "assemble-choice-20261116.json").read_text(encoding="utf-8"))
    state = GameState(); state.local_id = raw["local_id"]
    state.entities = {item["id"]: Entity(**item) for item in raw["entities"]}
    choice = Choice(**raw["choice"])
    state.choices[choice.id] = choice
    state.player_names[state.local_id] = "Local"
    state.players = {1: 2, 2: 3}
    state.entity(3).tags.update(CARDTYPE="PLAYER", CONTROLLER="2", RESOURCES="3", RESOURCES_USED="3", CURRENT_PLAYER="1")
    state.entities[10] = Entity(10, tags=dict(CARDTYPE="HERO", CONTROLLER="2", ZONE="PLAY", HEALTH="30"))
    state.entities[20] = Entity(20, tags=dict(CARDTYPE="HERO", CONTROLLER="1", ZONE="PLAY", HEALTH="30"))
    policy = Policy(Cards(data=raw["cards"]), strategy="balanced")
    policy.cards.enrich(state)
    return state, policy, choice


def real_result(state):
    parser = PowerParser(state)
    for line in (Path(__file__).parent / "fixtures" / "assemble-result-20261116.log").read_text(encoding="utf-8").splitlines():
        parser.feed(line)


def test_real_parts_prefer_known_rush_deathrattle_draw_without_donor_body(replay):
    state, policy, choice = replay
    before = {eid: dict(e.tags) for eid, e in state.entities.items()}
    action = policy.choose(state)
    assert (action.kind, action.source, action.choice_index) == ("choice", 98, 2)
    assert "保留1费1/1" in action.reason
    assert "突袭。亡语：抽一张牌。" in action.reason
    assert before == {eid: e.tags for eid, e in state.entities.items()}
    for eid in (96, 97):
        state.entity(eid).tags.update(COST="0", ATK="99", HEALTH="99")
    state.entity(98).tags.update(COST="30", ATK="0", HEALTH="1")
    again = policy.choose(state)
    assert again.source == 98 and again.score == action.score


def test_part_index_tracks_the_actual_choice_packet_not_a_screen_guess(replay):
    state, policy, choice = replay
    choice.entities = [98, 99, 96, 97]
    action = policy.choose(state)
    assert (action.source, action.choice_index) == (98, 0)


@pytest.mark.parametrize("boundary", ["no_source", "wrong_target", "output_owner", "output_creator",
                                      "donor_creator", "donor_owner", "donor_zone", "ambiguous_half",
                                      "duplicate_id", "wrong_count", "done", "unknown_parts"])
def test_malformed_or_unknown_assemble_never_falls_back_to_regular_discover(replay, boundary):
    state, policy, choice = replay
    if boundary == "no_source": choice.source = 0
    elif boundary == "wrong_target": state.entity(60).tags["ASSEMBLE_TARGET"] = "500"
    elif boundary == "output_owner": state.entity(95).tags["CONTROLLER"] = "1"
    elif boundary == "output_creator": state.entity(95).tags["CREATOR"] = "500"
    elif boundary == "donor_creator": state.entity(97).tags["CREATOR"] = "500"
    elif boundary == "donor_owner": state.entity(97).tags["CONTROLLER"] = "1"
    elif boundary == "donor_zone": state.entity(97).tags["ZONE"] = "GRAVEYARD"
    elif boundary == "ambiguous_half": state.entity(97).tags["CRAFTABLE_SECOND_HALF_DBID"] = "1"
    elif boundary == "duplicate_id": choice.entities[-1] = 98
    elif boundary == "wrong_count": choice.maximum = 2
    elif boundary == "done": choice.done = True
    else:
        for cid in ("CORE_LOE_039", "CORE_WC_701"):
            policy.cards.by_id[cid]["text"] = "战吼：随机变形所有随从。"
    assert policy._choose_discover(state, choice) is None


def test_actual_result_preserves_base_identity_stats_but_replaces_effect(replay):
    state, policy, choice = replay
    real_result(state)
    output = state.entity(95)
    assert choice.done and output.card_id == "CORE_BT_480"
    assert (output.zone, output.num("COST"), output.num("ATK"), output.health) == ("HAND", 1, 1, 1)
    assert output.num("CRAFTABLE_SECOND_HALF_DBID") == 117030
    assert policy.text(output) == "流放：对所有敌方随从造成1点伤害。"
    assert "抽" not in policy.text(output)
    policy.cards.enrich(state)  # Base metadata cannot overwrite live hybrid meaning.
    assert policy.text(output) == "流放：对所有敌方随从造成1点伤害。"
    assert policy.mechanic(output, "OUTCAST") and not policy.mechanic(output, "DEATHRATTLE")
    assert not policy.mechanic(output, "RUSH")  # Only the donor's lower half was taken.


def test_actual_outcast_aoe_is_not_a_draw_and_requires_real_hand_edge(replay, monkeypatch):
    state, policy, _ = replay
    real_result(state)
    output = state.entity(95)
    state.entities[500] = Entity(500, tags=dict(CARDTYPE="MINION", CONTROLLER="1", ZONE="PLAY", ATK="2", HEALTH="1"))
    monkeypatch.setattr(policy, "_draw_value", lambda *_: pytest.fail("assembled payload no longer draws"))
    assert policy.damage(output, state) == 1
    active = policy._play_value(output, state)[0]
    for eid, pos in ((201, 1), (202, 3)):
        state.entities[eid] = Entity(eid, tags=dict(CARDTYPE="MINION", CONTROLLER="2", ZONE="HAND", ZONE_POSITION=str(pos)))
    output.tags["ZONE_POSITION"] = "2"
    assert policy.damage(output, state) == 0
    assert policy._play_value(output, state)[0] < active


def test_known_first_half_keeps_draw_payload_without_crediting_immediate_draw(replay, monkeypatch):
    state, policy, _ = replay
    output = state.entity(95)
    output.tags.update(ASSEMBLED_MINION="1", CRAFTABLE_FIRST_HALF_DBID="117030", ZONE="HAND", OUTCAST="0")
    assert policy.text(output) == "突袭。亡语：抽一张牌。"
    assert policy.mechanic(output, "RUSH") and policy.mechanic(output, "DEATHRATTLE")
    assert not policy.mechanic(output, "OUTCAST")
    monkeypatch.setattr(policy, "_draw_value", lambda *_: pytest.fail("deathrattle is not an immediate draw"))
    assert policy._play_value(output, state)[0] > 0


@pytest.mark.parametrize("dbf", [None, "1", "999999999", "not-a-dbf"])
def test_unknown_or_missing_output_part_has_only_actual_body_credit(replay, dbf):
    state, policy, _ = replay
    output = state.entity(95)
    output.tags.update(ASSEMBLED_MINION="1", ZONE="HAND")
    if dbf is not None: output.tags["CRAFTABLE_SECOND_HALF_DBID"] = dbf
    assert policy.text(output) == ""
    assert policy.damage(output, state) == 0
    score, reason = policy._play_value(output, state)
    assert score == pytest.approx(7.775)
    assert "部件效果未核实" in reason


def test_unknown_assembled_body_cannot_create_a_guaranteed_attack_plan(replay):
    state, policy, _ = replay
    output = state.entity(95)
    output.tags.update(ASSEMBLED_MINION="1", ZONE="PLAY", ATK="30", CRAFTABLE_SECOND_HALF_DBID="999999999")
    from lushi.state import Option
    assert policy._attack_plan(state, [Option(1, "POWER", 95, targets=[20], has_targets=True)]) is None


def test_prior_real_opposing_assembly_uses_only_completed_battlecry_and_live_stats():
    raw = json.loads((Path(__file__).parent / "fixtures" / "paladin-ticket2-lethal-state.json").read_text(encoding="utf-8"))
    policy = Policy(Cards(data=raw["cards"]), strategy="balanced")
    entity = Entity(**next(e for e in raw["entities"] if e["id"] == 83))
    assert policy.text(entity) == "战吼：获得+2/+2和一项随机额外效果。"
    assert (entity.num("ATK"), entity.health, policy.mechanic(entity, "WINDFURY")) == (5, 2, True)
    assert "敌方随从死亡后" not in policy.text(entity)
    entity.tags["ZONE"] = "HAND"
    assert policy.text(entity) == ""  # No speculative +2/+2 or random-keyword result.
