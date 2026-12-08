"""END_016 resource costs, including the actual hunter equip/attack states."""
import json
from pathlib import Path

import pytest

from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option


def replay_state(index):
    raw = json.loads((Path(__file__).parent / "fixtures" / "hunter-claw-real-states.json").read_text(encoding="utf-8"))
    sample = raw["states"][index]
    state = GameState()
    state.local_id = sample["local_id"]
    state.players = {int(pid): eid for pid, eid in sample["players"].items()}
    state.entities = {entry["id"]: Entity(**entry) for entry in sample["entities"]}
    state.options = [Option(**entry) for entry in sample["options"]]
    state.options_id = sample["options_id"]
    state.options_version = sample["options_version"]
    state.options_valid = True
    state.created = True
    return state, Policy(Cards(data=raw["cards"]), strategy="balanced")


def test_real_equip_state_includes_known_remaining_discard_burden(monkeypatch):
    state, policy = replay_state(0)
    with monkeypatch.context() as patch:
        patch.setattr(policy, "_time_claw_discard_cost", lambda *_: (0, []))
        old = policy.choose(state)
        assert old.source == 74 and old.score == pytest.approx(21)
    new = policy.choose(state)
    weapon = next(a for a in policy.last_candidates if a.kind == "play" and a.source == 74)
    assert weapon.score == pytest.approx(12.9)
    assert "最多3次最高费弃牌负担8.1" in weapon.reason
    assert new.source == 60 and new.score == pytest.approx(17.225)


def test_real_attack_score_charges_actual_discard_without_forcing_a_new_action(monkeypatch):
    state, policy = replay_state(1)
    with monkeypatch.context() as patch:
        patch.setattr(policy, "_time_claw_discard_cost", lambda *_: (0, []))
        old = policy.choose(state)
        assert old.source == 80 and old.target == 78 and old.score == pytest.approx(12)
    new = policy.choose(state)
    assert new.source == 80 and new.target == 78  # This replay still prefers the same swing.
    assert new.score == pytest.approx(9.3)
    assert "牵星短弓" in new.reason and "资源损失2.7" in new.reason
    assert state.entity(69).zone == "HAND"  # Scoring never performs the discard.


def test_highest_cost_uses_current_tags_and_ties_take_greatest_known_loss():
    state, policy = replay_state(1)
    weapon = policy.weapon(state, state.local_id)
    loss, victims = policy._time_claw_discard_cost(weapon, state)
    assert loss == pytest.approx(2.7) and [e.id for e in victims] == [69]
    state.entities[500] = Entity(500, "YOG_516", tags=dict(CONTROLLER="2", ZONE="HAND", CARDTYPE="MINION", COST="6"))
    loss, victims = policy._time_claw_discard_cost(weapon, state)
    assert loss == pytest.approx(6.7) and [e.id for e in victims] == [500]
    state.entity(500).tags["COST"] = "0"
    state.entity(69).tags["COST"] = "0"
    _, victims = policy._time_claw_discard_cost(weapon, state)
    assert [e.id for e in victims] == [60]  # Live 3-mana card, not printed 6/9-mana values.


@pytest.mark.parametrize("disabled", ["empty_hand", "silenced", "broken", "other_weapon", "not_in_play"])
def test_no_discard_cost_when_effect_cannot_apply(disabled):
    state, policy = replay_state(1)
    weapon = policy.weapon(state, state.local_id)
    if disabled == "empty_hand":
        for entity in state.group(state.local_id, "HAND"):
            entity.tags["ZONE"] = "GRAVEYARD"
    elif disabled == "silenced":
        weapon.tags["SILENCED"] = "1"
    elif disabled == "broken":
        weapon.tags["DAMAGE"] = str(weapon.num("DURABILITY", weapon.num("HEALTH")))
    elif disabled == "other_weapon":
        weapon.card_id = "TTN_088"
    elif disabled == "not_in_play":
        weapon.tags["ZONE"] = "GRAVEYARD"
    assert policy._time_claw_discard_cost(weapon, state) == (0, [])


def test_equipping_does_not_discard_the_weapon_or_imaginary_future_draws():
    state, policy = replay_state(0)
    for entity in state.group(state.local_id, "HAND"):
        if entity.id != 74:
            entity.tags["ZONE"] = "GRAVEYARD"
    weapon = state.entity(74)
    assert policy._time_claw_discard_cost(weapon, state, 3) == (0, [])
    state.entity(71).tags.update(ZONE="HAND", COST="0")
    loss, victims = policy._time_claw_discard_cost(weapon, state, 3)
    assert loss == 4.5 and [e.id for e in victims] == [71]


def test_immediate_hero_lethal_keeps_priority_and_does_not_charge_postwin_discard():
    state, policy = replay_state(1)
    target = policy.hero(state, 1)
    target.tags.update(HEALTH="4", DAMAGE="0", ARMOR="0")
    score, reason = policy._attack_value(policy.hero(state, 2), target, state)
    assert score == 2000 and "立即斩杀" in reason and "弃" not in reason
    action = policy.choose(state)
    assert action.target == target.id and action.score >= 2000


def test_equip_for_immediate_lethal_keeps_priority():
    state, policy = replay_state(0)
    policy.hero(state, 1).tags.update(HEALTH="4", DAMAGE="0", ARMOR="0")
    score, reason = policy._play_value(state.entity(74), state)
    assert score == 1300 and "斩杀" in reason and "弃" not in reason


def test_minion_attack_does_not_pay_hero_weapon_discard_cost(monkeypatch):
    state, policy = replay_state(1)
    monkeypatch.setattr(policy, "_time_claw_discard_cost", lambda *_: pytest.fail("minion attack cannot trigger weapon discard"))
    score, reason = policy._attack_value(state.entity(48), policy.hero(state, 1), state)
    assert score > 0 and "弃" not in reason
