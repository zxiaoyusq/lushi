"""Immediate Rush rewards respect the visible attack restrictions."""
import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState


def position():
    s = GameState()
    s.local_id = 2
    s.players = {1: 2, 2: 3}
    s.entity(3).tags.update(CURRENT_PLAYER="1", RESOURCES="7")
    s.entities[80] = Entity(80, tags=dict(CARDTYPE="HERO", CONTROLLER="2", ZONE="PLAY", HEALTH="30"))
    s.entities[78] = Entity(78, tags=dict(CARDTYPE="HERO", CONTROLLER="1", ZONE="PLAY", HEALTH="30"))
    cards = Cards(data=[{"id": "TTN_080", "name": "神秘动物饲养员", "type": "MINION", "cost": 3,
                         "attack": 3, "health": 3, "mechanics": ["RUSH"],
                         "text": "突袭。战吼：如果你控制一个攻击力大于或等于4的随从，便获得+2/+2。"}])
    p = Policy(cards, strategy="balanced")
    s.entities[61] = Entity(61, "TTN_080", tags=dict(CONTROLLER="2", ZONE="HAND"))
    cards.enrich(s)
    return s, p, s.entity(61)


def minion(s, eid, attack, health, owner=1, **tags):
    e = Entity(eid, tags={"CARDTYPE": "MINION", "CONTROLLER": str(owner), "ZONE": "PLAY",
                         "ATK": str(attack), "HEALTH": str(health), **{k: str(v) for k, v in tags.items()}})
    s.entities[eid] = e
    return e


def test_two_taunts_block_actual_low_health_treant_bonus():
    # 013348, turn 14: two 4/6 Desert Nestmatrons protect a 6/2 Treant.
    s, p, card = position()
    minion(s, 19, 4, 6, TAUNT=1)
    minion(s, 145, 4, 6, TAUNT=1)
    minion(s, 128, 6, 2)
    score, reason = p._play_value(card, s)
    assert score == pytest.approx(11.075)
    assert "突袭可立即处理" not in reason


def test_without_taunt_same_treant_is_an_immediate_rush_target():
    s, p, card = position()
    minion(s, 128, 6, 2)
    score, reason = p._play_value(card, s)
    assert score == pytest.approx(16.925)
    assert "突袭可立即处理" in reason


def test_bonus_uses_killable_taunt_instead_of_more_valuable_protected_body():
    s, p, card = position()
    taunt = minion(s, 19, 1, 2, TAUNT=1)
    minion(s, 128, 9, 2)
    assert p._play_value(card, s)[0] == pytest.approx(11.075 + p._kill_value(taunt, s)*.5)


@pytest.mark.parametrize("card_id", ["CORE_BT_187", "BT_187"])
@pytest.mark.parametrize("inactive", [None, "SILENCED", "DORMANT"])
def test_active_friendly_kayn_preserves_ignore_taunt_exception(card_id, inactive):
    s, p, card = position()
    minion(s, 19, 4, 6, TAUNT=1)
    minion(s, 128, 6, 2)
    kayn = minion(s, 90, 3, 5, owner=2)
    kayn.card_id = card_id
    if inactive:
        kayn.tags[inactive] = "1"
    assert p._play_value(card, s)[0] == pytest.approx(11.075 if inactive else 16.925)


@pytest.mark.parametrize("keyword", ["STEALTH", "IMMUNE"])
def test_unattackable_taunt_does_not_block_other_targets(keyword):
    s, p, card = position()
    minion(s, 19, 4, 6, TAUNT=1, **{keyword: 1})
    minion(s, 128, 6, 2)
    assert p._play_value(card, s)[0] == pytest.approx(16.925)


@pytest.mark.parametrize("keyword", ["STEALTH", "IMMUNE", "DIVINE_SHIELD"])
def test_unattackable_or_shielded_low_health_target_has_no_kill_bonus(keyword):
    s, p, card = position()
    minion(s, 128, 6, 2, **{keyword: 1})
    assert p._play_value(card, s)[0] == pytest.approx(11.075)
