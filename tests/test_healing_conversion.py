"""Live one-shot healing conversion; no invented replayed treatment action."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Action, Policy
from lushi.state import Entity, GameState, Option, PowerParser


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "priest-healing-conversion-state.json").read_text(encoding="utf-8"))
    s = GameState()
    s.local_id = raw["local_id"]
    s.players = {int(k): v for k, v in raw["players"].items()}
    s.entities = {e["id"]: Entity(**e) for e in raw["entities"]}
    s.options = [Option(**o) for o in raw["options"]]
    s.options_valid = True
    s.options_id = raw["options_id"]
    s.options_version = raw["options_version"]
    p = Policy(Cards(data=raw["cards"]), "balanced")
    p.cards.enrich(s)
    return s, p


def test_real_legal_heal_packet_stops_valuing_damage_to_two_health_tolvir_as_healing(replay):
    s, p = replay
    assert s.local_id == 1 and s.options_id == 14
    assert s.entity(2).num("HEALING_DOES_DAMAGE") == 1
    power = next(o for o in s.options if o.entity_id == 69)
    assert power.legal and power.targets == [68, 70, 26, 30]
    assert s.entity(26).health == 2 and s.entity(26).num("DAMAGE") == 4
    before = deepcopy(s.entity(2).tags)
    assert p._target_value(s.entity(69), s.entity(26), s)[0] < -100
    assert p._target_value(s.entity(69), s.entity(70), s)[0] == pytest.approx(2.4)
    assert s.entity(2).tags == before  # Scoring does not consume the live flag.
    assert p.damage(s.entity(69), s) == 0  # Not reusable by two-spell damage planning.


def test_choice_uses_only_actual_enemy_target_then_zero_tag_restores_normal_healing(replay):
    s, p = replay
    s.options = [o for o in s.options if o.entity_id in (0, 69)]
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("hero_power", 69, 70)
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = "0"
    s.entity(68).tags["HEALING_DOES_DAMAGE_HINT"] = "1"
    assert not p._healing_reversed(s)
    action = p.choose(s)
    assert (action.source, action.target) == (69, 26)


def test_conversion_cannot_invent_an_enemy_target(replay):
    s, p = replay
    s.options = [Option(0, "END_TURN"), Option(3, "POWER", 69, targets=[68, 26, 30], has_targets=True)]
    assert p.choose(s).kind == "end_turn"


@pytest.mark.parametrize("text", ["恢复所有生命值。", "恢复2点生命值。抽一张牌。", "如果你受伤，恢复2点生命值。"])
def test_unknown_or_compound_healing_is_not_predicted_as_damage(replay, text):
    s, p = replay
    p.cards.by_id[s.entity(69).card_id]["text"] = text
    assert p._target_value(s.entity(69), s.entity(70), s)[0] < -100


@pytest.mark.parametrize("flag", ["0", "-1", "unknown"])
def test_only_positive_live_player_flag_reverses_healing(replay, flag):
    s, p = replay
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = flag
    s.entity(3).tags["HEALING_DOES_DAMAGE"] = "1"
    s.entity(68).tags["HEALING_DOES_DAMAGE_HINT"] = "1"
    assert not p._healing_reversed(s)
    assert p._target_value(s.entity(69), s.entity(26), s)[0] == pytest.approx(2.4)


@pytest.mark.parametrize("source_kind", ["minion", "weapon", "random_lifesteal", "attack_heal"])
def test_active_conversion_prevents_attack_and_planner_from_claiming_safe_lifesteal(replay, source_kind):
    s, p = replay
    s.entity(68).tags.update(HEALTH="2", DAMAGE="0", ATK="4")
    s.entity(70).tags.update(HEALTH="2", DAMAGE="0")
    source = Entity(500, "audit-rush", tags=dict(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION",
                                               ATK="4", HEALTH="4", LIFESTEAL="1"))
    p.cards.by_id["audit-rush"] = {"id": "audit-rush", "type": "MINION", "text": "吸血"}
    s.entities[500] = source
    if source_kind == "weapon":
        source.tags["CARDTYPE"] = "WEAPON"
        source.tags["DURABILITY"] = "2"
        source = s.entity(68)
    if source_kind in ("random_lifesteal", "attack_heal"):
        source.tags["LIFESTEAL"] = "0"
        p.cards.by_id["audit-rush"]["text"] = ("攻击时有50%几率获得吸血。" if source_kind == "random_lifesteal"
                                               else "在本随从攻击并消灭一个随从后，为本随从恢复所有生命值。")
    option = Option(9, "POWER", source.id, targets=[70], has_targets=True)
    s.options = [Option(0, "END_TURN"), option]
    assert p._attack_value(source, s.entity(70), s)[0] < -100
    assert p._attack_plan(s, [option]) is None
    assert p._attack_damage_followup(s, Action("attack", source.id, 70)) is None
    assert p.choose(s).kind == "end_turn"
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = "0"
    assert p.choose(s).kind == "attack"


def test_conversion_never_promotes_heals_into_the_two_spell_defense(replay):
    s, p = replay
    s.options = [o for o in s.options if o.entity_id in (0, 69)]
    p.choose(s)
    assert p._defensive_damage_plan(s, p.last_candidates) is None
    assert p._defensive_rush_plan(s, p.last_candidates) is None


def test_authoritative_player_change_and_reset_clear_conversion(replay):
    s, p = replay
    parser = PowerParser(s)
    parser.feed("D 02:29:56.7932910 GameState.DebugPrintPower() - TAG_CHANGE Entity=2 tag=HEALING_DOES_DAMAGE value=0")
    assert not p._healing_reversed(s)
    parser.feed("D 02:30:00.1968167 PowerTaskList.DebugPrintPower() - TAG_CHANGE Entity=2 tag=HEALING_DOES_DAMAGE value=1")
    assert not p._healing_reversed(s)  # Non-authoritative duplicate stream cannot re-enable it.
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = "1"
    s.reset()
    assert not p._healing_reversed(s)
