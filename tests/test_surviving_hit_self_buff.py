"""Stone Trogg's verified target-survives self buff is scored exactly once."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "warrior-stone-trogg-state.json").read_text(encoding="utf-8"))
    s = GameState(); s.local_id = raw["local_id"]
    s.players = {int(k): v for k, v in raw["players"].items()}
    s.entities = {e["id"]: Entity(**e) for e in raw["entities"]}
    s.options = [Option(**o) for o in raw["options"]]
    s.options_valid = True
    return s, Policy(Cards(data=raw["cards"]), strategy="balanced")


def test_real_last_turn_adds_known_self_taunt_instead_of_only_six_damage(replay, monkeypatch):
    s, p = replay
    before = {eid: deepcopy(s.entity(eid).tags) for eid in (123, 53, 97)}
    with monkeypatch.context() as patch:
        patch.setattr(p, "_surviving_hit_self_buff", lambda *_: (0, ""))
        old = p.choose(s)
        assert (old.source, old.target, old.score) == (123, 97, pytest.approx(34.825))
    action = p.choose(s)
    assert (action.source, action.target, action.score) == (123, 53, pytest.approx(40.45))
    assert "+6生命值和嘲讽" in action.reason and "不保证" in action.reason
    assert all(s.entity(eid).tags == tags for eid, tags in before.items())


@pytest.mark.parametrize("health,reborn,expected", [(6, 0, 0), (1, 0, 0), (6, 1, 0), (7, 0, 16.725)])
def test_actual_remaining_health_and_original_body_survival_control_bonus(replay, health, reborn, expected):
    s, p = replay
    s.entity(53).tags.update(HEALTH="10", DAMAGE=str(10-health), REBORN=str(reborn))
    assert p._surviving_hit_self_buff(s.entity(123), s.entity(53), s)[0] == pytest.approx(expected)


@pytest.mark.parametrize("keyword,base_damage_value", [("DIVINE_SHIELD", 2.0), ("IMMUNE", 0.0)])
def test_shield_or_immunity_preserves_target_without_fake_damage_credit(replay, keyword, base_damage_value):
    s, p = replay
    s.entity(53).tags.update(HEALTH="1", DAMAGE="0", **{keyword: "1"})
    bonus, _ = p._surviving_hit_self_buff(s.entity(123), s.entity(53), s)
    assert bonus == pytest.approx(16.725)
    score, _ = p._target_value(s.entity(123), s.entity(53), s)
    assert score == pytest.approx(base_damage_value + bonus)


def test_known_double_damage_can_kill_target_and_disable_conditional_buff(replay):
    s, p = replay
    p.cards.by_id[s.entity(53).card_id]["text"] = "受到的所有伤害翻倍。"
    assert s.entity(53).health == 8
    assert p._surviving_hit_self_buff(s.entity(123), s.entity(53), s)[0] == 0


def test_live_source_stats_are_preserved_and_existing_taunt_is_not_recredited(replay):
    s, p = replay
    source = s.entity(123)
    source.tags.update(ATK="10", HEALTH="12", DAMAGE="3", TAUNT="1")
    before = deepcopy(source.tags)
    assert p._surviving_hit_self_buff(source, s.entity(53), s)[0] == pytest.approx(3.375)
    assert source.tags == before


@pytest.mark.parametrize("change", ["extra", "conditional", "different_amount", "ordinary_damage"])
def test_only_complete_verified_rule_gets_self_buff_credit(replay, change):
    s, p = replay
    text = "战吼：对一个随从造成6点伤害。如果该随从依然存活，本随从获得+6生命值和嘲讽。"
    if change == "extra": text += "然后消灭本随从。"
    elif change == "conditional": text = "如果你控制龙，" + text
    elif change == "different_amount": text = text.replace("+6", "+8")
    else: text = "战吼：对一个随从造成6点伤害。"
    p.cards.by_id["BE_994"]["text"] = text
    assert p._surviving_hit_self_buff(s.entity(123), s.entity(53), s)[0] == 0
    assert p._target_value(s.entity(123), s.entity(53), s)[0] == pytest.approx(3.6)


@pytest.mark.parametrize("boundary", ["source_spell", "source_silenced", "source_dead", "target_hero", "target_dormant", "target_dead"])
def test_invalid_entity_conditions_do_not_project_buff(replay, boundary):
    s, p = replay
    source, target = s.entity(123), s.entity(53)
    if boundary == "source_spell": source.tags["CARDTYPE"] = "SPELL"
    elif boundary == "source_silenced": source.tags["SILENCED"] = "1"
    elif boundary == "source_dead": source.tags["DAMAGE"] = "8"
    elif boundary == "target_hero": target = p.hero(s, 2)
    elif boundary == "target_dormant": target.tags["DORMANT"] = "1"
    else: target.tags["DAMAGE"] = "8"
    assert p._surviving_hit_self_buff(source, target, s)[0] == 0


def test_survival_bonus_cannot_create_a_target_missing_from_actual_options(replay):
    s, p = replay
    for option in s.options:
        if option.entity_id == 123:
            option.targets = [eid for eid in option.targets if eid != 53]
    assert p.choose(s).target == 97


def test_immediate_actual_lethal_still_precedes_conditional_taunt(replay):
    s, p = replay
    p.hero(s, 2).tags.update(HEALTH="3", DAMAGE="0", ARMOR="0")
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("attack", 30, 66)
