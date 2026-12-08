"""Known Hunter deck mechanics, independent of desktop execution."""
from copy import deepcopy

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option, PowerParser


CARDS = [
    {"id": "VAC_934", "name": "搁浅巨鲸", "type": "MINION", "cost": 7, "attack": 4, "health": 20,
     "text": "嘲讽。战吼：对本随从造成10点伤害。", "mechanics": ["TAUNT", "BATTLECRY"]},
    {"id": "plain_taunt", "name": "净身材", "type": "MINION", "cost": 7, "attack": 4, "health": 10,
     "text": "嘲讽", "mechanics": ["TAUNT"]},
    {"id": "TIME_609", "name": "游侠将军希尔瓦娜斯", "type": "MINION", "cost": 3, "attack": 2, "health": 4,
     "text": "奇闻战吼：对所有敌人造成2点伤害。如果你使用过奥蕾莉亚或温蕾萨，每使用过一位，重复一次。",
     "mechanics": ["BATTLECRY"]},
    {"id": "reactive", "name": "受伤触发", "type": "MINION", "attack": 1, "health": 8,
     "text": "在本随从受到伤害后，为你的英雄恢复5点生命值。", "mechanics": ["TRIGGER_VISUAL"]},
    {"id": "WW_041", "name": "炉渣淤泥", "type": "MINION", "attack": 2, "health": 2,
     "text": "战吼，亡语：将一张淤泥桶置于你的牌库底。", "mechanics": ["BATTLECRY", "DEATHRATTLE"]},
]


@pytest.fixture
def position():
    state = GameState()
    state.local_id = 1
    state.players = {1: 2, 2: 3}
    state.entity(2).tags.update(CONTROLLER="1", CURRENT_PLAYER="1", RESOURCES="10", CARDTYPE="PLAYER")
    state.entity(3).tags.update(CONTROLLER="2", CARDTYPE="PLAYER")
    state.entities[10] = Entity(10, tags=dict(CARDTYPE="HERO", CONTROLLER="1", ZONE="PLAY", HEALTH="30", ATK="0"))
    state.entities[20] = Entity(20, tags=dict(CARDTYPE="HERO", CONTROLLER="2", ZONE="PLAY", HEALTH="30", ATK="0"))
    state.options_valid = True
    state.options = [Option(0, "END_TURN")]
    return state, Policy(Cards(data=CARDS), strategy="balanced")


def in_hand(state, policy, card_id, **tags):
    e = Entity(30, card_id, tags={"CARDTYPE": "MINION", "CONTROLLER": "1", "ZONE": "HAND",
                                **{k: str(v) for k, v in tags.items()}})
    state.entities[e.id] = e
    state.options.append(Option(1, "POWER", e.id))
    policy.cards.enrich(state)
    return e


def enemy(state, eid=40, health=3, **tags):
    e = Entity(eid, tags={"CARDTYPE": "MINION", "CONTROLLER": "2", "ZONE": "PLAY", "HEALTH": str(health),
                         "ATK": "3", **{k: str(v) for k, v in tags.items()}})
    state.entities[eid] = e
    return e


@pytest.mark.parametrize("attack,health", [(4, 20), (5, 21), (2, 15)])
def test_whale_is_valued_as_surviving_body_not_printed_health(position, attack, health):
    s, p = position
    whale = in_hand(s, p, "VAC_934", ATK=attack, HEALTH=health)
    before = deepcopy(whale.tags)
    expected = Entity(31, "plain_taunt", tags={**whale.tags, "HEALTH": str(health-10)})
    assert p._play_value(whale, s)[0] == pytest.approx(p._play_value(expected, s)[0])
    assert whale.tags == before


def test_whale_consumes_shield_instead_of_losing_ten_health(position):
    s, p = position
    whale = in_hand(s, p, "VAC_934", DIVINE_SHIELD=1)
    expected = Entity(31, "plain_taunt", tags={**whale.tags, "DIVINE_SHIELD": "0"})
    assert p._play_value(whale, s)[0] == pytest.approx(p._play_value(expected, s)[0])
    assert whale.num("DIVINE_SHIELD") == 1


def test_immune_whale_does_not_lose_health_or_shield(position):
    s, p = position
    whale = in_hand(s, p, "VAC_934", IMMUNE=1, DIVINE_SHIELD=1)
    expected = Entity(31, "plain_taunt", tags=dict(whale.tags))
    assert p._play_value(whale, s)[0] == pytest.approx(p._play_value(expected, s)[0])


def test_whale_that_dies_to_battlecry_is_not_counted_as_taunt(position):
    s, p = position
    whale = in_hand(s, p, "VAC_934", HEALTH=10)
    assert p._play_value(whale, s)[0] < 0


@pytest.mark.parametrize("played,repeats", [(set(), 1), ({"TIME_609t1"}, 2),
                                           ({"TIME_609t1", "TIME_609t2"}, 3)])
def test_sylvanas_repeated_damage_requires_distinct_confirmed_sisters(position, played, repeats):
    s, p = position
    s.played_card_ids[1] = played
    s.entity(20).tags["HEALTH"] = str(2*repeats)
    score, reason = p._sylvanas_battlecry_value(s)
    assert score >= 1000
    assert f"{repeats}次" in reason
    s.entity(20).tags["HEALTH"] = str(2*repeats+1)
    assert p._sylvanas_battlecry_value(s)[0] < 1000


def test_opponent_sisters_and_summoned_friendly_bodies_do_not_count(position):
    s, p = position
    s.played_card_ids[2] = {"TIME_609t1", "TIME_609t2"}
    s.entities[50] = Entity(50, "TIME_609t1", tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION", HEALTH="4", ATK="2"))
    s.entities[51] = Entity(51, "TIME_609t2", tags=dict(CONTROLLER="1", ZONE="GRAVEYARD", CARDTYPE="MINION"))
    s.entity(20).tags["HEALTH"] = "3"
    score, reason = p._sylvanas_battlecry_value(s)
    assert score < 1000 and "0位" in reason


def test_sylvanas_hits_enemy_hero_without_harming_friendly_board(position):
    s, p = position
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    sylvanas = in_hand(s, p, "TIME_609")
    s.entity(20).tags["HEALTH"] = "6"
    s.entity(10).tags["HEALTH"] = "1"
    s.entities[50] = Entity(50, tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION", HEALTH="1", ATK="1"))
    assert p.choose(s).source == sylvanas.id
    assert p.choose(s).score >= 1000
    assert s.entity(50).health == 1 and s.entity(10).health == 1


def test_sylvanas_second_wave_can_damage_a_previously_shielded_enemy(position):
    s, p = position
    target = enemy(s, health=3, DIVINE_SHIELD=1)
    single, _ = p._sylvanas_battlecry_value(s)
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    triple, _ = p._sylvanas_battlecry_value(s)
    assert triple > single + 5
    assert target.health == 3 and target.num("DIVINE_SHIELD") == 1


@pytest.mark.parametrize("effect", ["DEATHRATTLE", "REBORN"])
def test_unknown_death_prevents_predicting_later_waves_or_lethal(position, effect):
    s, p = position
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    s.entity(20).tags["HEALTH"] = "6"
    enemy(s, health=1, **{effect: 1})
    score, reason = p._sylvanas_battlecry_value(s)
    assert score < 1000 and "1/3" in reason and "不预支" in reason


def test_reactive_healing_prevents_claiming_repeated_lethal(position):
    s, p = position
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    s.entity(20).tags["HEALTH"] = "6"
    target = enemy(s, health=8)
    target.card_id = "reactive"
    score, reason = p._sylvanas_battlecry_value(s)
    assert score < 1000 and "1/3" in reason


def test_observed_sludge_deathrattle_does_not_interrupt_sister_damage(position):
    s, p = position
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    target = enemy(s, health=2)
    target.card_id = "WW_041"
    s.entity(20).tags["HEALTH"] = "6"
    score, reason = p._sylvanas_battlecry_value(s)
    assert score >= 1000 and "3次" in reason


def test_enemy_hero_immunity_prevents_sylvanas_lethal(position):
    s, p = position
    s.played_card_ids[1] = {"TIME_609t1", "TIME_609t2"}
    s.entity(20).tags.update(HEALTH="1", IMMUNE="1")
    assert p._sylvanas_battlecry_value(s)[0] < 1000


def play_line(card_id="TIME_609t1", player=1, zone="HAND", kind="PLAY", prefix="GameState"):
    return (f"D 00:41:19.5980779 {prefix}.DebugPrintPower() - BLOCK_START BlockType={kind} "
            f"Entity=[entityName=测试 id=34 zone={zone} zonePos=1 cardId={card_id} player={player}] "
            "EffectCardId=System.Collections.Generic.List`1[System.String] EffectIndex=0 Target=0 SubOption=-1")


def test_sister_history_records_only_authoritative_hand_plays_and_owners():
    parser = PowerParser()
    parser.feed(play_line())
    parser.feed(play_line())
    parser.feed(play_line(prefix="PowerTaskList"))
    parser.feed(play_line("TIME_609t2", kind="POWER"))
    parser.feed(play_line("TIME_609t2", zone="PLAY"))
    parser.feed(play_line("TIME_609t2", player=2))
    assert parser.state.played_card_ids == {1: {"TIME_609t1"}, 2: {"TIME_609t2"}}
    parser.feed(play_line("TIME_609t2"))
    assert parser.state.played_card_ids[1] == {"TIME_609t1", "TIME_609t2"}


def test_new_game_clears_sister_history():
    parser = PowerParser()
    parser.feed(play_line())
    parser.feed("D 00:45:00 GameState.DebugPrintPower() - CREATE_GAME")
    assert parser.state.played_card_ids == {}


def test_unknown_or_numeric_play_source_does_not_invent_history():
    parser = PowerParser()
    parser.feed("D 00:41:19 GameState.DebugPrintPower() - BLOCK_START BlockType=PLAY Entity=34 EffectCardId= EffectIndex=0 Target=0")
    assert parser.state.played_card_ids == {}
