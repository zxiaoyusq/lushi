import pytest

from lushi import paladin
from lushi.cards import Cards, decode_deck
from lushi.policy import Policy
from lushi.state import Choice, Option
from lushi.strategy_library import CTA_PALADIN, DATA_VERSION, PURE_PALADIN
from test_deck_variant_matching import edit_deck
from test_strategy_library import add, position


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def variant(cards, swaps=(), *, guide=PURE_PALADIN, sides=None):
    code = edit_deck(cards, guide.code, swaps, sides=sides)
    state = position("HERO_04")
    state.format_type = "FT_WILD" if guide == CTA_PALADIN else "FT_STANDARD"
    policy = Policy(cards)
    policy.bind_deck(state, DATA_VERSION, code, field=True)
    assert policy.starting_deck
    return state, policy


def opening(state, policy, *cards):
    ids = [add(state, 30 + i, cid).id for i, cid in enumerate(cards)]
    tossed = policy.mulligan(state, Choice(0, "me", "MULLIGAN", entities=ids))
    return [state.entity(i).card_id for i in ids if i not in tossed]


def test_fish_with_one_acceleration_already_in_hand(cards):
    state, policy = variant(cards, [("END_011", "MEND_802")])
    assert policy.family == "pure-paladin"
    assert opening(state, policy, "TLC_438", "END_011", "CATA_479") == ["END_011", "CATA_479"]
    fish = state.entity(30)
    value, reason = policy._play_value(fish, state)
    assert "随机" in reason and "加速光环" not in reason
    add(state, 40, "MEND_802", zone="GRAVEYARD", legal=False)
    assert policy._play_value(fish, state)[0] < value
    assert "已无" in policy._play_value(fish, state)[1]


def test_fish_weights_real_copies_and_prefers_self_as_target(cards):
    state, policy = variant(cards, [("CATA_472", "CORE_EX1_619")])
    fish = add(state, 30, "TLC_438")
    cards.enrich(state)
    mixed, reason = policy._play_value(fish, state)
    assert "随机" in reason
    first = add(state, 60, "END_011", zone="GRAVEYARD", legal=False)
    assert policy._play_value(fish, state)[0] < mixed
    first.tags["CREATOR"] = "900"  # A generated copy spent from hand.
    assert policy._play_value(fish, state)[0] == mixed
    add(state, 61, "CORE_EX1_619", zone="HAND", legal=False)
    guaranteed, reason = policy._play_value(fish, state)
    assert guaranteed > mixed and "加速光环" in reason
    add(state, 62, "EX1_360", zone="DECK", legal=False, CREATOR="900")
    assert policy._play_value(fish, state)[0] < guaranteed
    assert "随机" in policy._play_value(fish, state)[1]


def test_other_cheap_spells_do_not_unlock_a_five_drop_curve(cards):
    state, policy = variant(cards, [("END_011", "CORE_EX1_619")] * 2)
    assert policy.family == "pure-paladin"
    assert opening(state, policy, "TLC_438", "JAIL_327", "JAIL_516", "TIME_009") == ["JAIL_327"]
    assert "随机" in policy._play_value(state.entity(30), state)[1]


def test_missing_fish_can_keep_a_replacement_body_and_flight(cards):
    state, policy = variant(cards, [("TLC_438", "BE_152")] * 2)
    assert opening(state, policy, "BE_152", "CATA_479", "TIME_009") == ["BE_152", "CATA_479"]
    assert policy.starting_deck["TLC_438"] == 0
    aura = add(state, 41, "CATA_480", zone="SECRET", legal=False)
    value, reason = policy._play_value(state.entity(30), state)
    aura.tags["ZONE"] = "GRAVEYARD"
    assert "祝福" in reason and policy._play_value(state.entity(30), state)[0] < value


def test_commander_changes_only_its_selected_two_drop(cards):
    deck = decode_deck(PURE_PALADIN.code)
    owner, old, new = (cards.get(cid)["dbfId"] for cid in ("JAIL_397", "JAIL_328", "BE_152"))
    for selections in ([], [(old, 2, owner)], [(old, 1, owner), (new, 1, owner)],
                       [(cards.get("END_011")["dbfId"], 1, owner)]):
        actual = paladin.starting_deck(cards, {**deck, "sideboards": selections})
        assert sum(actual.values()) == 30
    state, policy = variant(cards, sides=[(new, 1, owner)])
    assert policy.family == "pure-paladin" and policy.starting_deck["BE_152"] == 0
    assert policy.remaining_copies(state, {"BE_152"}) == 10
    assert policy.remaining_copies(state, {"JAIL_328"}) == 0
    commander = add(state, 65, "JAIL_397", zone="PLAY", legal=False)
    add(state, 66, "BE_152", zone="HAND", legal=False, CREATOR=str(commander.id))
    assert policy.remaining_copies(state, {"BE_152"}) == 9
    without = {**deck, "cards": [(dbf, n) for dbf, n in deck["cards"] if dbf != owner]}
    assert paladin.starting_deck(cards, without)["JAIL_328"] == 0


def test_recruiters_without_commander_and_with_one_then_no_target(cards):
    swaps = [("JAIL_397", "EDR_259"), ("TLC_438", "MEND_802"), ("TLC_438", "MEND_802"),
             ("CORE_ICC_038", "BE_153")]
    state, policy = variant(cards, swaps, sides=[])
    assert policy.family == "pure-paladin"
    assert opening(state, policy, "JAIL_327", "JAIL_516", "TIME_009") == []
    recruiter = state.entity(31)
    assert "最多拉出1个" in policy._play_value(recruiter, state)[1]
    add(state, 40, "CORE_ICC_038", zone="HAND", legal=False)
    assert "最多拉出0个" in policy._play_value(recruiter, state)[1]
    generated = add(state, 41, "BE_152", zone="DECK", legal=False, CREATOR="900")
    assert "最多拉出1个" in policy._play_value(recruiter, state)[1]
    generated.tags["COST"] = "3"
    assert "最多拉出0个" in policy._play_value(recruiter, state)[1]


def test_sentry_and_bruiser_follow_last_real_neutral(cards):
    state, policy = variant(cards, [("CATA_474", "EDR_856")])
    sentry = add(state, 30, "JAIL_035")
    bruiser = add(state, 31, "JAIL_328", CREATOR="900")
    cards.enrich(state)
    assert "额外召唤0个" in policy._play_value(sentry, state)[1]
    inactive = policy._play_value(bruiser, state)[0]
    add(state, 40, "EDR_856", zone="HAND", legal=False)
    assert "额外召唤2个" in policy._play_value(sentry, state)[1]
    assert policy._play_value(bruiser, state)[0] > inactive
    add(state, 41, "CS2_182", zone="DECK", legal=False, CREATOR="900")
    assert "额外召唤0个" in policy._play_value(sentry, state)[1]
    sentry.tags["POWERED_UP"] = "1"
    assert "额外召唤2个" in policy._play_value(sentry, state)[1]


def test_gelbin_counts_distinct_actual_auras_and_generated_cards(cards):
    state, policy = variant(cards)
    gelbin = add(state, 30, "TIME_009")
    state.opening_deck_entities[1] = {30, 40, 41, 42}
    for i, cid in enumerate(("END_011", "END_011", "CORE_BT_514")):
        add(state, 40 + i, cid, zone="DECK", legal=False)
    cards.enrich(state)
    assert "1种不同光环" in policy._play_value(gelbin, state)[1]
    aura = add(state, 50, "TOY_808", zone="DECK", legal=False, CREATOR="901")
    assert "2种不同光环" in policy._play_value(gelbin, state)[1]
    aura.tags["ZONE"] = "SECRET"
    assert "TOY_808" in paladin.active_auras(state)
    assert not paladin.is_aura_card(cards.get("RLK_909"))


def test_call_to_arms_only_keeps_sword_or_recruits_with_targets(cards):
    state, policy = variant(cards, [("DMF_236", "EX1_008"), ("DMF_236", "EX1_008"),
                                    ("EX1_136", "BE_152")], guide=CTA_PALADIN)
    assert policy.family == "cta-paladin"
    assert opening(state, policy, "AV_137", "BAR_875", "LOOT_093") == ["AV_137", "LOOT_093"]
    state.opening_deck_entities[1] = {30, 31, 32, 60}
    add(state, 60, "YOP_031", zone="DECK", legal=False)
    assert opening(state, policy, "AV_137", "LOOT_093", "ETC_318") == ["AV_137"]
    assert "最多拉出1个" in policy._play_value(state.entity(31), state)[1]
    assert "最多拉出0个" in policy._play_value(state.entity(32), state)[1]


def test_crusader_aura_with_non_windfury_replacement_attackers(cards):
    state, policy = variant(cards, [("YOP_031", "BE_152")] * 2, guide=CTA_PALADIN)
    aura = add(state, 30, "LEG_TTN_908")
    add(state, 40, "BE_152", zone="PLAY", targets=[20], ATK="8")
    action = policy.choose(state)
    assert action.source == aura.id and "十字军光环" in action.reason and "风怒" not in action.reason


def test_standalone_flight_can_play_without_a_reference_partner(cards):
    state, policy = variant(cards, [("CATA_479", "MEND_802")] * 2)
    dragon = add(state, 30, "CATA_479t", CREATOR="999")
    add(state, 31, "JAIL_328", legal=False)
    state.options = [Option(0, "END_TURN"), Option(1, "POWER", dragon.id)]
    action = policy.choose(state)
    assert action.source == dragon.id and "只召唤" in action.reason
    assert "同源" not in action.reason


def test_oathbound_uses_a_generated_blessing_after_deck_holy_spells_run_out(cards):
    state, policy = variant(cards, [("CATA_480", "BE_146")])
    aura = add(state, 30, "BE_146")
    state.opening_deck_entities[1] = {30, 40, 41}
    add(state, 40, "BE_152", zone="PLAY", legal=False)
    add(state, 41, "JAIL_035", zone="DECK", legal=False)
    cards.enrich(state)
    assert policy._play_value(aura, state)[0] < 0
    add(state, 31, "BE_152t", targets=[40], CREATOR="40")
    action = policy.choose(state)
    assert action.source == aura.id and "太阳的祝福" in action.reason


def test_low_overlap_pure_core_keeps_the_actual_curve(cards):
    replacements = (("TIME_019", "BE_152"), ("TIME_700", "TIME_015"), ("CATA_472", "BE_229"),
                    ("CATA_475", "CORE_CFM_753"), ("CATA_479", "MEND_800"), ("CORE_ICC_038", "CORE_EX1_362"))
    state, policy = variant(cards, replacements * 2)
    assert policy.guide is None and policy.family == "pure-paladin"
    assert opening(state, policy, "BE_152", "JAIL_327", "TIME_009") == ["BE_152", "JAIL_327"]


def test_unobserved_deck_does_not_prove_a_tutor_has_no_targets(cards):
    state, policy = position("HERO_04"), Policy(cards)
    for i, cid in enumerate(("TLC_438", "JAIL_516", "TIME_009", "ETC_318")):
        tutor = add(state, 40 + i, cid)
        cards.enrich(state)
        assert "尚未确认" in paladin.play_value(policy, tutor, state)[1]
    add(state, 50, "END_011", zone="DECK", legal=False)
    add(state, 51, "BE_152", zone="DECK", legal=False, COST="1")
    add(state, 52, "", zone="DECK", legal=False)
    assert "已见1张" in paladin.play_value(policy, state.entity(40), state)[1]
    assert "公开目标可拉出1个" in paladin.play_value(policy, state.entity(41), state)[1]
    assert "已见1种不同光环" in paladin.play_value(policy, state.entity(42), state)[1]
    assert "公开目标可拉出1个" in paladin.play_value(policy, state.entity(43), state)[1]
