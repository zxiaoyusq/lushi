from datetime import datetime

import pytest

from lushi.cards import Cards
from lushi.config import Config
from lushi.engine import Engine
from lushi.policy import Policy
from lushi.state import Choice
from lushi.strategy_library import CTA_PALADIN, DATA_VERSION, PURE_PALADIN
from test_deck_variant_matching import edit_deck
from test_strategy_library import add, position


SEED = "AAEBAd+qBgrnywKPggOdqQOE+wPlsATEngbQngajoAaVswbRggcK3Ary0AL6/gKVzQPXzgPB0QPO+gXDuAbJ5AaEmQcAAA=="
THIEF = "AAEBAdG+BQiH9wPwnwShtgS43ATF5AT9xAXX0gbn2AcG9/wCorYE8tsE7fcFzsAGna0HAAEC6e0G/cQFwIQH/cQFAAA="
WARRIOR = ("AAEBAce+BShLwxagzgLP5wL8owO4uQOPzgOT0AP5jATlsASMtgSMtwTvzgSO1AS42QSX7wTipAX9xAWh+wWLlAb3lwafngbRngb"
           "HpAaRqAavqAbsqQbQsAbVugaOvwauwAa6wQb6yQbzygaq6gap9Qbujwfblwfqpwf8rwcAAAEGw+oC/cQF784E/cQF0Z4G/cQF9bMGx6QG97MGx6QG7t4Gx6QGAAA=")


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


@pytest.mark.parametrize(("code", "hero", "family", "required"), [
    (SEED, "HERO_07", "seedlock", "SW_091"),
    (THIEF, "HERO_09", "thief-priest", "JAIL_430"),
    (WARRIOR, "HERO_01", "highlander-igneous-warrior", "TID_714"),
])
def test_local_engines_can_work_independently_of_a_ranked_sample(cards, code, hero, family, required):
    state, policy = position(hero), Policy(cards)
    state.format_type = "FT_WILD"
    policy.bind_deck(state, DATA_VERSION, code, field=True)
    assert policy.guide is None and policy.deck_match is None and policy.study is None
    assert policy.family == family and policy.is_deck_core(required)
    if family == "thief-priest":
        assert sum(policy.starting_deck.values()) == 20
        assert policy.remaining_copies(state, ["LOOT_093"]) is None
    if family == "seedlock":
        ids = [add(state, 30 + i, cid).id for i, cid in enumerate(("SW_091", "EX1_620", "TTN_462"))]
        assert policy.mulligan(state, Choice(1, "me", "MULLIGAN", entities=ids)) == ids[1:]
        assert "任务" in policy._play_value(state.entity(30), state)[1]
        # The self-damage cards still exist after the quest itself is cut.
        policy.bind_deck(state, DATA_VERSION, edit_deck(cards, SEED, [("SW_091", "ICC_041")]), field=True)
        assert policy.family != "seedlock" and not policy.is_deck_core("SW_091")
    state.format_type = "FT_STANDARD"
    policy.bind_deck(state, DATA_VERSION, code, field=True)
    assert policy.core_plan is None and policy.starting_deck is None


def test_last_copy_of_call_to_arms_and_actual_curve(cards):
    state, policy = position("HERO_04"), Policy(cards)
    state.format_type = "FT_WILD"
    swap = ("LOOT_093", "CS2_088")
    policy.bind_deck(state, DATA_VERSION, edit_deck(cards, CTA_PALADIN.code, [swap]), field=True)
    assert policy.family == "cta-paladin" and policy.deck_match.overlap == 29
    assert policy.is_deck_core("LOOT_093") and policy.starting_deck["LOOT_093"] == 1
    policy.bind_deck(state, DATA_VERSION, edit_deck(cards, CTA_PALADIN.code, [swap, swap]), field=True)
    assert policy.family != "cta-paladin" and policy.paladin_deck is None
    assert "战斗号角" in policy.unmet_core and "实际曲线" in policy.profile_name


def test_engine_accepts_the_late_queue_record_for_this_game(tmp_path, cards, monkeypatch):
    class ReviewedDay(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 1, 12)
    monkeypatch.setattr("lushi.engine.datetime", ReviewedDay)
    (tmp_path / "Hearthstone.log").write_text("BattleNet version: Data = 37003")
    engine, state = Engine(Config()), position("HERO_04")
    state.create_clock = "12:00:05"
    engine.follower.path = tmp_path / "Power.log"
    engine.policy = Policy(cards)
    engine.queued_deck = (engine.follower.generation, PURE_PALADIN.code)
    engine.sync_strategy(state)
    assert engine.policy.deck_match.exact
    variant = edit_deck(cards, PURE_PALADIN.code, [("END_011", "MEND_802")])
    (tmp_path / "Decks.log").write_text("D 12:00:04 Finding Game With Deck:\nD 12:00:04 " + variant + "\n")
    engine.sync_strategy(state)
    assert engine.policy.starting_deck["END_011"] == 1
    assert engine.strategy_record["reference_overlap"] == 29 and not engine.strategy_record["reference_exact"]
