from datetime import date

import pytest

from lushi.cards import Cards, decode_deck, printed_text
from lushi.ladder_snapshot import ENTRIES, STUDY_DAY
from lushi.old_gods import ABILITIES
from lushi.policy import Policy
from lushi.state import Choice, Entity, GameState, Option
from lushi.strategy_library import (CLASS_NAMES, DATA_VERSION, LADDER_GUIDES, PURE_PALADIN, guides_for,
                                    identify_deck, ladder_applies, ladder_cards_apply, observed_opponent, study_for)


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


@pytest.mark.parametrize("guide", LADDER_GUIDES, ids=lambda g: g.study.family)
def test_reference_list_and_all_main_sideboard_effects_resolve(cards, guide):
    entry = guide.study
    decoded = decode_deck(entry.code)
    main = {cards.by_dbf[dbf]["id"] for dbf, _ in decoded["cards"]}
    references = set((entry.openers + " " + entry.signals + " " + entry.engines + " " + entry.toss).split())
    for cid, enablers in entry.pairs:
        references.update((cid, *enablers))
    assert references <= main
    assert sum(n for _, n in decoded["cards"]) in (30, 40)
    assert all(cards.by_dbf[dbf]["name"] and cards.by_dbf[owner]["id"] in main
               for dbf, _, owner in decoded["sideboards"])
    assert entry.games >= 100 and all(n >= 100 for _, _, n in entry.matchups + entry.opening_impact)
    assert all(c in main for c, _, _ in entry.opening_impact)
    assert identify_deck(cards, entry.code, entry.hero, DATA_VERSION, entry.format, field=True) == guide
    other = "FT_WILD" if entry.format == "FT_STANDARD" else "FT_STANDARD"
    assert identify_deck(cards, entry.code, entry.hero, DATA_VERSION, other, field=True) is None


def test_research_covers_each_hero_in_both_formats_and_preserves_own_pure_list(cards):
    for fmt in ("FT_STANDARD", "FT_WILD"):
        assert {e.hero for e in ENTRIES if e.format == fmt} == set(CLASS_NAMES)
        lists = guides_for(fmt, field=True)
        assert len({g.code for g in lists}) == len(lists)
    assert identify_deck(cards, PURE_PALADIN.code, "PALADIN", DATA_VERSION, field=True) is PURE_PALADIN
    assert study_for(PURE_PALADIN, "FT_STANDARD").games == 2524
    assert guides_for("GT_ARENA", field=True) == ()


def position(fmt="FT_STANDARD", hero="HERO_01"):
    state = GameState()
    state.created, state.local_id, state.options_valid = True, 1, True
    state.game_type, state.format_type = "GT_RANKED", fmt
    state.players = {1: 2, 2: 3}
    state.entity(2).tags.update(CURRENT_PLAYER="1", RESOURCES="8")
    state.game.tags.update(TURN="9", STEP="MAIN_ACTION")
    for eid, cid, owner in ((10, hero, "1"), (20, "HERO_08", "2")):
        state.entities[eid] = Entity(eid, cid, tags=dict(CARDTYPE="HERO", ZONE="PLAY", CONTROLLER=owner, HEALTH="30"))
    state.options = [Option(0, "END_TURN")]
    return state


def test_sample_date_and_card_compatibility_are_independent(cards):
    assert ladder_applies(DATA_VERSION, STUDY_DAY)
    assert not ladder_applies(DATA_VERSION, date(2026, 12, 2))
    assert ladder_cards_apply(DATA_VERSION, date(2026, 12, 2))
    assert not ladder_cards_apply(DATA_VERSION, date(2026, 11, 30))
    assert not ladder_cards_apply(37200, date(2026, 12, 2))
    state, policy = position(hero="HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code, mechanics=True)
    assert policy.study is None and policy.guide is PURE_PALADIN and policy.tactics
    state.game_type = "GT_ARENA"
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code, field=True)
    assert policy.study is None and policy.guide is None and policy.tactics is None


def test_pirate_opener_requires_another_pirate_and_never_keeps_patches(cards):
    guide = next(g for g in LADDER_GUIDES if g.family == "pirate-warrior")
    state, policy = position("FT_WILD"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, guide.code, field=True)
    for eid, cid in enumerate(("DRG_056", "CFM_637", "CAP_106"), 30):
        state.entities[eid] = Entity(eid, cid, tags={"ZONE": "HAND", "CONTROLLER": "1"})
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 31, 32])
    assert set(policy.mulligan(state, choice)) == {30, 31, 32}
    state.entity(32).card_id = "CAP_107"
    assert policy.mulligan(state, choice) == [31]


def test_known_opposing_engine_only_affects_confirmed_cost_of_removal(cards):
    state, policy = position(), Policy(cards)
    shaman = observed_opponent("SHAMAN", {"JAIL_850", "JAIL_800"}, field=True)
    assert shaman and shaman.family == "zee-shaman"
    assert observed_opponent("SHAMAN", {"JAIL_800"}, field=True) is None
    target = Entity(42, "CORE_WC_042", tags={"ZONE": "PLAY", "CONTROLLER": "2", "ATK": "3", "HEALTH": "3"})
    original = policy._kill_value(target, state)
    policy.opponent_guide = shaman
    assert policy._kill_value(target, state) == original + 5
    target.tags["SILENCED"] = "1"
    assert policy._kill_value(target, state) == policy.minion_value(target)


@pytest.mark.parametrize("cid,skill,target", [
    ("BE_009", "BE_009t2", 20), ("BE_013", "BE_013t1", 0), ("BE_784", "BE_784t2", 0),
])
def test_chosen_old_god_uses_actual_suboption_and_target(cards, cid, skill, target):
    state, policy = position(), Policy(cards)
    state.entities[40] = Entity(40, cid, tags={"ZONE": "PLAY", "CONTROLLER": "1"})
    state.entities[41] = Entity(41, skill)
    sub = Option(3, "POWER", 41, targets=[target] if target else [], has_targets=bool(target))
    state.options.append(Option(4, "POWER", 40, subs=[sub]))
    state.entity(20).tags["DAMAGE"] = "25"
    policy.bind_deck(state, DATA_VERSION, field=True)
    action = policy.choose(state)
    assert (action.kind, action.source, action.target, action.option_index, action.sub_index) == ("titan", 40, target, 4, 3)
    sub.error = "EXHAUSTED"
    assert policy.choose(state).kind == "end_turn"


@pytest.mark.parametrize("raw,expected", [
    ("造成6点伤害。0造成24点伤害。", "造成6点伤害。\n四倍效果　造成24点伤害。"),
    ("造成6点伤害。", "造成6点伤害。"),
])
def test_god_ability_only_displays_an_upgrade_when_supplied(raw, expected):
    assert printed_text({"id": "BE_013t1", "text": raw}) == expected


def test_conditional_text_in_the_card_browser_and_god_abilities(cards):
    assert "123141" not in printed_text(cards.get("CATA_479"))
    assert "10只" in printed_text(cards.get("SW_075"))
    # Newer card data describes the multiplier on the parent only.
    assert "四倍" in printed_text(cards.get("BE_013"))
    assert "造成6点伤害" in printed_text(cards.get("BE_013t1"))
    assert all(len(powers) == 4 and all(printed_text(cards.get(cid)) for cid in powers) for powers in ABILITIES.values())
