"""Printed and live body values for verified unconditional battlecry self damage."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.draft import DraftAdvisor, battlecry_self_damage, printed_deployed_body
from lushi.policy import Policy
from lushi.state import Entity, GameState


@pytest.fixture
def cards():
    return json.loads((Path(__file__).parent / "fixtures" / "battlecry-self-damage-cards.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("card_id,health,amount", [("CORE_ULD_271", 3, 3), ("VAC_934", 10, 10)])
def test_actual_printed_cards_use_deployed_health_and_are_not_removal(cards, card_id, health, amount):
    card = next(c for c in cards if c["id"] == card_id)
    before = deepcopy(card)
    f = DraftAdvisor.features(card)
    assert f.body and f.survival and not f.removal and not f.aoe and not f.triggered_removal
    assert printed_deployed_body(card) == (health, {"BATTLECRY", "TAUNT"}, amount)
    plain = {**card, "id": "PLAIN", "text": "嘲讽。", "health": health, "mechanics": ["TAUNT"]}
    advisor = DraftAdvisor(Cards(data=cards))
    score, reasons = advisor._base(card)
    assert score == pytest.approx(advisor._base(plain)[0])
    assert any("不计为敌方解牌" in reason for reason in reasons)
    assert card == before


@pytest.mark.parametrize("immune", [False, True])
def test_draft_printed_shield_is_consumed_instead_of_health(cards, immune):
    card = deepcopy(next(c for c in cards if c["id"] == "CORE_ULD_271"))
    card["mechanics"] += ["DIVINE_SHIELD"] + (["IMMUNE"] if immune else [])
    card["text"] = ("免疫。" if immune else "") + "圣盾。嘲讽。战吼：对本随从造成3点伤害。"
    health, mechanics, _ = printed_deployed_body(card)
    assert health == 6
    assert ("DIVINE_SHIELD" in mechanics) == immune
    plain = {**card, "text": "嘲讽。", "mechanics": list(mechanics)}
    advisor = DraftAdvisor(Cards(data=[]))
    assert advisor._base(card)[0] == pytest.approx(advisor._base(plain)[0])


@pytest.mark.parametrize("text", [
    "嘲讽。战吼：如果你控制另一个随从，对本随从造成3点伤害。",
    "嘲讽。战吼：在下个回合开始时，对本随从造成3点伤害。",
    "嘲讽。亡语：对本随从造成3点伤害。",
    "嘲讽。战吼：对你的英雄造成3点伤害。",
    "嘲讽。战吼：对一个随从造成3点伤害。",
    "嘲讽。战吼：对所有敌方随从造成3点伤害。",
    "嘲讽。战吼：对本随从造成3点伤害，然后抽两张牌。",
])
def test_delayed_conditional_other_target_and_extra_effects_are_not_projected(cards, text):
    card = {**cards[0], "text": text, "health": 6}
    assert battlecry_self_damage(text) == 0
    assert printed_deployed_body(card)[0] == 6


def test_conditional_self_damage_is_not_enemy_removal_but_enemy_aoe_still_is(cards):
    base = next(c for c in cards if c["id"] == "CORE_ULD_271")
    conditional = {**base, "text": "战吼：如果你控制野兽，对本随从造成3点伤害。"}
    assert not DraftAdvisor.features(conditional).removal
    aoe = {**base, "text": "战吼：对所有敌方随从造成3点伤害。"}
    assert DraftAdvisor.features(aoe).removal and DraftAdvisor.features(aoe).aoe


@pytest.mark.parametrize("card_id", ["CORE_ULD_271", "VAC_934"])
@pytest.mark.parametrize("variant", ["plain", "buffed_damaged", "shield", "immune_shield", "double_damage", "silenced"])
def test_live_policy_preserves_tags_and_evaluates_actual_post_damage_body(cards, card_id, variant):
    card = deepcopy(next(c for c in cards if c["id"] == card_id))
    amount = 3 if card_id == "CORE_ULD_271" else 10
    if variant == "double_damage":
        card["text"] += "受到的所有伤害翻倍。"
    plain = {**card, "id": "PLAIN", "text": "嘲讽。" + ("受到的所有伤害翻倍。" if variant == "double_damage" else ""), "mechanics": ["TAUNT"]}
    policy = Policy(Cards(data=[card, plain]), strategy="balanced")
    state = GameState(); state.local_id = 1
    state.entities[10] = Entity(10, tags=dict(CARDTYPE="HERO", CONTROLLER="1", ZONE="PLAY", HEALTH="30"))
    state.entities[20] = Entity(20, tags=dict(CARDTYPE="HERO", CONTROLLER="2", ZONE="PLAY", HEALTH="30"))
    tags = dict(CARDTYPE="MINION", CONTROLLER="1", ZONE="HAND", COST=str(card["cost"]),
                ATK=str(card["attack"]), HEALTH=str(card["health"]), DAMAGE="0")
    if variant == "buffed_damaged":
        tags.update(ATK=str(card["attack"] + 2), HEALTH=str(card["health"] + 4), DAMAGE="2")
    elif variant in ("shield", "immune_shield"):
        tags["DIVINE_SHIELD"] = "1"
        if variant == "immune_shield": tags["IMMUNE"] = "1"
    elif variant == "double_damage":
        tags["HEALTH"] = str(amount * 2 + 4)
    elif variant == "silenced":
        tags.update(SILENCED="1", TAUNT="0")
    source = Entity(30, card_id, tags=tags)
    expected = Entity(31, "PLAIN", tags=dict(tags))
    if variant not in ("immune_shield", "silenced"):
        if variant == "shield": expected.tags["DIVINE_SHIELD"] = "0"
        else: expected.tags["DAMAGE"] = str(int(tags["DAMAGE"]) + amount * (2 if variant == "double_damage" else 1))
    state.entities[30] = source
    before = dict(source.tags)
    assert policy._play_value(source, state)[0] == pytest.approx(policy._play_value(expected, state)[0])
    assert source.tags == before


def test_known_self_damage_death_is_not_a_standing_body(cards):
    card = {**next(c for c in cards if c["id"] == "CORE_ULD_271"), "health": 3}
    f = DraftAdvisor.features(card)
    assert not f.body and not f.early and not f.survival
    assert DraftAdvisor(Cards(data=[card]))._base(card)[0] <= 12
