"""A return-to-hand buff is not an immediate buff to the current board."""
from copy import deepcopy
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
    p = Policy(Cards(data=raw["cards"]), strategy="balanced")
    return s, p


def test_real_saloon_target_is_not_credited_with_an_immediate_plus_two_buff(replay, monkeypatch):
    s, p = replay
    before = deepcopy(s.entity(29).tags)
    with monkeypatch.context() as patch:
        patch.setattr(p, "_bounce_buff_value", lambda source, target, state, *_: (
            4 + target.health * .4 + 3 * any(o.entity_id == target.id and o.legal for o in state.options)
            + 2 * p.mechanic(target, "DIVINE_SHIELD"), "old in-place buff assumption"))
        old = p.choose(s)
        assert (old.source, old.target, old.score) == (23, 29, pytest.approx(18.425))
    chosen = p.choose(s)
    assert (chosen.source, chosen.target) != (23, 29)
    bounced = next(a for a in p.last_candidates if a.source == 23 and a.target == 29)
    assert bounced.score == pytest.approx(-20.0175)
    assert "先离场回手" in bounced.reason and "尚未使用的攻击" in bounced.reason
    assert s.entity(29).tags == before


@pytest.mark.parametrize("text", [
    "战吼：将一个友方随从移回你的手牌，使其获得+2/+2。",
    "战吼：将一个友方随从移回手牌，并使其获得+2/+2。",
    "将一个友方随从移回手牌，并使其获得+2/+2。",
])
def test_both_verified_rule_and_arrow_wording_have_same_bounce_semantics(replay, text):
    s, p = replay
    p.cards.by_id["WW_423"]["text"] = text
    score, reason = p._target_value(s.entity(23), s.entity(29), s)
    assert score == pytest.approx(-29.4425) and "延迟手牌收益" in reason


def test_unspent_attack_and_redeployment_budget_are_explicit_costs(replay):
    s, p = replay
    ready, _ = p._target_value(s.entity(23), s.entity(29), s)
    s.options = [o for o in s.options if o.entity_id != 29]
    s.entity(29).tags.update(EXHAUSTED="1", NUM_ATTACKS_THIS_TURN="1")
    spent, _ = p._target_value(s.entity(23), s.entity(29), s)
    assert spent - ready == 20
    player = s.entity(s.players[s.local_id])
    player.tags["RESOURCES_USED"] = str(player.num("RESOURCES_USED") + 1)
    deferred, reason = p._target_value(s.entity(23), s.entity(29), s)
    assert deferred < spent and "印刷3费" in reason


def test_damaged_body_is_cheaper_to_remove_without_granting_in_place_healing(replay):
    s, p = replay
    s.options = [o for o in s.options if o.entity_id != 29]
    healthy, _ = p._target_value(s.entity(23), s.entity(29), s)
    s.entity(29).tags["DAMAGE"] = "4"
    hurt, reason = p._target_value(s.entity(23), s.entity(29), s)
    assert hurt > healthy
    assert s.entity(29).health == 1 and "回手" in reason


@pytest.mark.parametrize("boundary", ["enemy", "hand", "self", "dead", "full_hand", "conditional", "additional_effect"])
def test_unverified_or_invalid_bounce_never_falls_through_to_positive_buff(replay, boundary):
    s, p = replay
    target = s.entity(29)
    if boundary == "enemy": target.tags["CONTROLLER"] = "2"
    elif boundary == "hand": target.tags["ZONE"] = "HAND"
    elif boundary == "self": target = s.entity(23)
    elif boundary == "dead": target.tags["DAMAGE"] = "5"
    elif boundary == "full_hand":
        for eid in range(500, 511):
            s.entities[eid] = Entity(eid, tags=dict(CONTROLLER="1", ZONE="HAND", CARDTYPE="SPELL"))
    elif boundary == "conditional":
        p.cards.by_id["WW_423"]["text"] = "战吼：如果你控制机械，将一个友方随从移回手牌，并使其获得+2/+2。"
    else:
        p.cards.by_id["WW_423"]["text"] += "然后消灭所有其他随从。"
    assert p._target_value(s.entity(23), target, s)[0] <= -1000


def test_ordinary_in_place_buff_is_unchanged(replay):
    s, p = replay
    p.cards.by_id["WW_423"]["text"] = "使一个友方随从获得+2/+2。"
    assert p._target_value(s.entity(23), s.entity(29), s)[0] == 9


def test_returning_current_taunt_under_threat_has_additional_defensive_cost(replay):
    s, p = replay
    p.hero(s, s.local_id).tags.update(HEALTH="1", DAMAGE="0", ARMOR="0")
    s.options = [o for o in s.options if o.entity_id != 29]
    ordinary, _ = p._target_value(s.entity(23), s.entity(29), s)
    s.entity(29).tags["TAUNT"] = "1"
    taunt, _ = p._target_value(s.entity(23), s.entity(29), s)
    assert taunt < ordinary - 8
