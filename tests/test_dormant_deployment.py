"""Known entry Dormant delays the body and every combat keyword it carries."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Action, Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "warrior-dormant-rush-state.json").read_text(encoding="utf-8"))
    s = GameState(); s.local_id = raw["local_id"]
    s.players = {int(k): v for k, v in raw["players"].items()}
    s.entities = {e["id"]: Entity(**e) for e in raw["entities"]}
    s.options = [Option(**o) for o in raw["options"]]
    s.options_valid = True
    return s, Policy(Cards(data=raw["cards"]), strategy="balanced")


def test_real_felmaw_has_delayed_body_not_immediate_rush_removal(replay):
    s, p = replay
    before = deepcopy(s.entity(24).tags)
    action = p.choose(s)
    assert (action.source, action.score) == (23, pytest.approx(11.815))
    delayed = next(a for a in p.last_candidates if a.source == 24)
    assert delayed.score == pytest.approx(4.7266666667)  # Old real plan was 17.085.
    assert "入场休眠2回合" in delayed.reason and "突袭可立即处理" not in delayed.reason
    assert s.entity(24).tags == before


def test_same_live_body_without_entry_dormant_retains_original_immediate_rush_value(replay):
    s, p = replay
    p.cards.by_id["CORE_BT_156"]["text"] = "突袭"
    assert p.choose(s).source == 24
    assert next(a for a in p.last_candidates if a.source == 24).score == pytest.approx(17.085)


@pytest.mark.parametrize("keyword", ["RUSH", "CHARGE", "TAUNT", "DIVINE_SHIELD", "LIFESTEAL"])
def test_sleeping_keywords_give_no_immediate_attack_or_protection_credit(replay, keyword):
    s, p = replay
    before = p._play_value(s.entity(24), s)[0]
    s.entity(24).tags[keyword] = "1"
    p.hero(s, s.local_id).tags.update(HEALTH="1", DAMAGE="0", ARMOR="0")
    assert p._play_value(s.entity(24), s)[0] == before


def test_future_body_uses_actual_hand_buffs_and_discount_depends_on_known_turns(replay):
    s, p = replay
    base = p._play_value(s.entity(24), s)[0]
    s.entity(24).tags.update(ATK="5", HEALTH="7")
    buffed, reason = p._play_value(s.entity(24), s)
    assert buffed > base and "未来5/7" in reason
    p.cards.by_id["CORE_BT_156"]["text"] = "休眠1回合。突袭"
    assert p._play_value(s.entity(24), s)[0] > buffed
    p.cards.by_id["CORE_BT_156"]["text"] = "休眠3回合。突袭"
    assert p._play_value(s.entity(24), s)[0] < buffed


@pytest.mark.parametrize("text", ["战吼：使一个敌方随从休眠2回合。", "如果你控制龙，则休眠2回合。", "突袭"])
def test_other_target_or_conditional_dormancy_is_not_parsed_as_entry_dormant(replay, text):
    s, p = replay
    p.cards.by_id["CORE_BT_156"]["text"] = text
    assert "入场休眠" not in p._play_value(s.entity(24), s)[1]


def test_wake_effect_is_not_credited_as_an_immediate_battlecry(replay):
    s, p = replay
    base = p._play_value(s.entity(24), s)[0]
    p.cards.by_id["CORE_BT_156"]["text"] = "休眠2回合。唤醒时，对所有敌方随从造成99点伤害。"
    assert p._play_value(s.entity(24), s)[0] == base


def test_dormant_rush_cannot_bypass_delay_via_defensive_projection(replay):
    s, p = replay
    for e in s.entities.values():
        if e.zone == "PLAY" and e.kind in ("MINION", "WEAPON"):
            e.tags["ZONE"] = "GRAVEYARD"
    p.cards.by_id["plain_enemy"] = {"id": "plain_enemy", "type": "MINION", "text": ""}
    s.entities[500] = Entity(500, "plain_enemy", tags=dict(CONTROLLER="2", CARDTYPE="MINION", ZONE="PLAY", ATK="9", HEALTH="3"))
    p.hero(s, s.local_id).tags.update(HEALTH="5", DAMAGE="0", ARMOR="0")
    p.hero(s, 2).tags["ATK"] = "0"
    s.options = [Option(1, "POWER", 24)]
    candidate = Action("play", source=24, option_index=1)
    assert p._defensive_rush_plan(s, [candidate]) is None
    # Positive control: this same 3/5 really would remove the only 9-attack
    # threat if it entered ready, so rejection is the Dormant rule boundary.
    p.cards.by_id["CORE_BT_156"]["text"] = "突袭"
    assert p._defensive_rush_plan(s, [candidate]) is not None
