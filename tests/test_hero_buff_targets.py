"""A prospective hero attack must respect currently visible restrictions."""
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


@pytest.fixture
def replay():
    raw = json.loads((Path(__file__).parent / "fixtures" / "dh-saloon-bounce-state.json").read_text(encoding="utf-8"))
    s = GameState(); s.local_id = raw["local_id"]
    s.players = {int(k): v for k, v in raw["players"].items()}
    s.entities = {e["id"]: Entity(**e) for e in raw["entities"]}
    s.options = [Option(**o) for o in raw["options"]]
    s.options_valid = True
    return s, Policy(Cards(data=raw["cards"]), strategy="balanced")


def test_real_zero_attack_hero_cannot_kill_one_health_bodies_behind_seven_seven_taunt(replay):
    s, p = replay
    assert s.entity(64).num("ATK") == 0
    assert not next(o for o in s.options if o.entity_id == 64).legal
    assert p._buff_value(s.entity(65), s)[0] == 1
    assert "解场" not in p._buff_value(s.entity(65), s)[1]
    p.choose(s)
    skill = next(a for a in p.last_candidates if a.source == 65)
    assert skill.score == pytest.approx(1.88)  # Previously 16.22 from inaccessible 1/1s.


@pytest.mark.parametrize("restriction", [None, "STEALTH", "IMMUNE", "DORMANT"])
def test_absent_hidden_or_immune_taunt_does_not_block_potential_attack(replay, restriction):
    s, p = replay
    if restriction is None:
        s.entity(41).tags["TAUNT"] = "0"
    else:
        s.entity(41).tags[restriction] = "1"
    # No current hero targets at zero attack, but gaining attack enables a
    # prospective kill; execution must later reread the actual Options.
    assert p._buff_value(s.entity(65), s)[0] == pytest.approx(15.34)


@pytest.mark.parametrize("card_id", ["CORE_BT_187", "BT_187"])
@pytest.mark.parametrize("inactive", [None, "SILENCED", "DORMANT", "dead", "enemy"])
def test_only_active_friendly_kayn_bypasses_taunt(replay, card_id, inactive):
    s, p = replay
    kayn = Entity(500, card_id, tags=dict(CARDTYPE="MINION", CONTROLLER="1", ZONE="PLAY", ATK="3", HEALTH="5"))
    s.entities[500] = kayn
    if inactive == "dead": kayn.tags["DAMAGE"] = "5"
    elif inactive == "enemy": kayn.tags["CONTROLLER"] = "2"
    elif inactive: kayn.tags[inactive] = "1"
    assert p._buff_value(s.entity(65), s)[0] == pytest.approx(15.34 if inactive is None else 1)


@pytest.mark.parametrize("keyword", ["STEALTH", "IMMUNE", "DIVINE_SHIELD"])
def test_inaccessible_or_shielded_one_health_targets_give_no_kill_bonus(replay, keyword):
    s, p = replay
    s.entity(41).tags["TAUNT"] = "0"
    for eid in (51, 86, 88): s.entity(eid).tags[keyword] = "1"
    assert p._buff_value(s.entity(65), s)[0] == 5.5


def test_killable_taunt_itself_can_receive_kill_credit(replay):
    s, p = replay
    s.entity(41).tags.update(HEALTH="1", DAMAGE="0")
    assert p._buff_value(s.entity(65), s)[0] == pytest.approx(13 + p._kill_value(s.entity(41), s) * .45)


@pytest.mark.parametrize("blocked", [None, "TAUNT", "IMMUNE", "STEALTH", "DIVINE_SHIELD"])
def test_immediate_hero_lethal_retains_priority_only_when_visibly_reachable(replay, blocked):
    s, p = replay
    enemy = p.hero(s, 2)
    enemy.tags.update(HEALTH="1", DAMAGE="0", ARMOR="0")
    s.entity(41).tags["TAUNT"] = "1" if blocked == "TAUNT" else "0"
    if blocked and blocked != "TAUNT": enemy.tags[blocked] = "1"
    score, _ = p._buff_value(s.entity(65), s)
    assert (score == 1200) == (blocked is None)
