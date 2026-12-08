from base64 import b64encode

import pytest

from lushi import old_gods, standard_tactics, wild_tactics
from lushi.cards import Cards, decode_deck
from lushi.policy import Policy
from lushi.state import Choice, PowerParser
from lushi.strategy_library import DATA_VERSION, LADDER_GUIDES
from test_strategy_library import position
from test_wild_tactics import place


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def variant(cards, family, hero, replacements=()):
    guide = next(g for g in LADDER_GUIDES if g.family == family)
    code = guide.code
    if replacements:
        deck = decode_deck(code)
        assert not deck["sideboards"]
        swapped = {cards.get(old)["dbfId"]: cards.get(new)["dbfId"] for old, new in replacements}
        main = {swapped.get(dbf, dbf): n for dbf, n in deck["cards"]}
        assert sum(main.values()) == 30
        payload = bytearray()
        def write(n):
            while n >= 128:
                payload.append(128 | n & 127)
                n >>= 7
            payload.append(n)
        for n in (0, 1, deck["format"], 1, deck["heroes"][0]):
            write(n)
        for count in (1, 2):
            group = sorted(dbf for dbf, n in main.items() if n == count)
            write(len(group))
            for dbf in group:
                write(dbf)
        write(0)
        code = b64encode(payload).decode()
    state = position(hero, mana=6)
    state.format_type = guide.study.format
    policy = Policy(cards)
    policy.bind_deck(state, DATA_VERSION, code, field=True)
    assert policy.starting_deck is not None
    return policy, state


def test_rogue_rejects_missing_or_drawn_last_tutor_target_and_can_hit_a_weapon(cards):
    p, s = variant(cards, "nzoth-rogue", "HERO_03", [("RLK_217", "CS2_231")])
    info = place(p, s, 30, "SW_405", targets=[])
    assert p.choose(s).kind == "end_turn"
    choice = Choice(1, "", "MULLIGAN", 0, 1, [info.id])
    assert p.mulligan(s, choice) == [info.id]
    weapon = place(p, s, 31, "JAIL_503", "DECK", CREATOR=99)
    assert p.choose(s).source == info.id
    weapon.tags["ZONE"] = "HAND"
    assert p.choose(s).kind == "end_turn"

    p, s = variant(cards, "nzoth-rogue", "HERO_03")
    info = place(p, s, 30, "SW_405", targets=[])
    assert p.choose(s).source == info.id
    place(p, s, 31, "RLK_217")
    assert p.choose(s).kind == "end_turn"


def test_two_illusionist_copies_need_only_one_real_other_deathrattle(cards):
    p, s = variant(cards, "nzoth-rogue", "HERO_03")
    repeat = place(p, s, 30, "BE_017t4", "SETASIDE")
    illusionist = place(p, s, 31, "RLK_217", "PLAY")
    two = wild_tactics.nzoth_ability_value(p, repeat, illusionist, s)[0]
    place(p, s, 32, "REV_015", "HAND")
    assert wild_tactics.nzoth_ability_value(p, repeat, illusionist, s)[0] == two > 0
    last = place(p, s, 33, "REV_015", "GRAVEYARD")
    place(p, s, 34, "RLK_217", "DECK", CREATOR=99)
    place(p, s, 35, "JAIL_503", "DECK", CREATOR=99)
    assert wild_tactics.nzoth_ability_value(p, repeat, illusionist, s)[0] < 0
    last.tags["ZONE"] = "DECK"  # Shuffled the same real entity back.
    assert wild_tactics.nzoth_ability_value(p, repeat, illusionist, s)[0] == two


def test_reveler_cannot_copy_itself_but_can_copy_one_minion_twice(cards):
    p, s = variant(cards, "nzoth-rogue", "HERO_03")
    repeat = place(p, s, 30, "BE_017t4", "SETASIDE")
    reveler = place(p, s, 31, "REV_015", "PLAY")
    place(p, s, 32, "RLK_217", "HAND")
    healthy = wild_tactics.nzoth_ability_value(p, repeat, reveler, s)[0]
    place(p, s, 33, "BE_017", "HAND")
    assert healthy > 0 > wild_tactics.nzoth_ability_value(p, repeat, reveler, s)[0]


def test_boar_sacrifice_without_recursive_package_still_values_real_healing(cards):
    full, original = variant(cards, "boarlock", "HERO_07")
    p, s = variant(cards, "boarlock", "HERO_07", [("BE_017", "CS2_231")])
    for policy, state in ((full, original), (p, s)):
        place(policy, state, 30, "LOOT_017", targets=[31])
        place(policy, state, 31, "SW_075", "PLAY")
    assert full.choose(original).source == 30
    assert p.choose(s).kind == "end_turn"
    s.entity(10).tags["DAMAGE"] = "15"
    assert (p.choose(s).source, p.choose(s).target) == (30, 31)


def test_treant_draws_one_remaining_large_minion_once_and_requires_a_discard_for_dinomancer(cards):
    p, s = variant(cards, "boarlock", "HERO_07")
    repeat = place(p, s, 30, "BE_017t4", "SETASIDE")
    tree = place(p, s, 31, "EDR_485", "PLAY")
    one = wild_tactics.nzoth_ability_value(p, repeat, tree, s)[0]
    god = place(p, s, 32, "BE_017", "HAND")
    assert one > 0 > wild_tactics.nzoth_ability_value(p, repeat, tree, s)[0]
    place(p, s, 33, "JAIL_718", "DECK", CREATOR=99)
    place(p, s, 34, "CS2_182", "DECK", CREATOR=99)
    assert wild_tactics.nzoth_ability_value(p, repeat, tree, s)[0] == one
    dino = place(p, s, 35, "UNG_830", "PLAY")
    god.tags["ZONE"] = "GRAVEYARD"
    assert wild_tactics.nzoth_ability_value(p, repeat, dino, s)[0] < 0  # A burn also goes here.
    source = place(p, s, 36, "CATA_490", "PLAY")
    god.tags["LAST_AFFECTED_BY"] = str(source.id)
    assert wild_tactics.nzoth_ability_value(p, repeat, dino, s)[0] > 0


def test_cthun_checks_starting_list_even_after_the_real_copy_is_drawn(cards):
    full, original = variant(cards, "void-cthun-dh", "HERO_10")
    cut, altered = variant(cards, "void-cthun-dh", "HERO_10", [("BE_013", "CS2_231")])
    for p, s in ((full, original), (cut, altered)):
        place(p, s, 30, "BE_014", targets=[])
    value = full._play_value(original.entity(30), original)[0]
    actual = place(full, original, 31, "BE_013")
    assert full._play_value(original.entity(30), original)[0] == value
    actual.tags["ZONE"] = "GRAVEYARD"
    place(cut, altered, 31, "BE_013", "DECK", CREATOR=99)
    assert value == full._play_value(original.entity(30), original)[0] > cut._play_value(altered.entity(30), altered)[0] > 0
    assert standard_tactics.weak_openers(cut, altered, [altered.entity(30)]) == {30}


def test_chef_druid_limited_draws_and_hand_buffs_are_independent(cards):
    p, s = variant(cards, "chef-druid", "HERO_06")
    s.opening_deck_entities[1] = {41, 42}
    recipe = place(p, s, 30, "JAIL_866", targets=[])
    buff = place(p, s, 31, "BE_208", targets=[])
    first = place(p, s, 41, "BE_855", "DECK")
    other = place(p, s, 42, "CATA_130", "DECK")
    two = p._play_value(recipe, s)[0]
    other.tags["ZONE"] = "GRAVEYARD"
    one = p._play_value(recipe, s)[0]
    first.tags["ZONE"] = "HAND"
    assert two > one > 0 > p._play_value(recipe, s)[0]
    assert p.choose(s).source == buff.id  # Its +2/+2 still applies.
    first.tags["ZONE"] = "GRAVEYARD"
    assert p.choose(s).kind == "end_turn"


def test_curator_counts_multitribe_card_once_and_retains_taunt_body(cards):
    p, s = variant(cards, "zee-shaman", "HERO_02")
    s.opening_deck_entities[1] = {40, 41}
    curator = place(p, s, 30, "CORE_KAR_061", targets=[])
    base = p._play_value(curator, s)[0]
    amalgam = place(p, s, 40, "GIL_681", "DECK")
    one = p._play_value(curator, s)[0]
    place(p, s, 41, "TLC_482", "DECK")
    assert p._play_value(curator, s)[0] > one > base > 0
    amalgam.tags["ZONE"] = "HAND"
    assert p._play_value(curator, s)[0] == one


def test_pylons_has_independent_cycle_only_with_an_active_auctioneer_or_discount(cards):
    p, s = variant(cards, "miracle-druid", "HERO_06")
    pylon = place(p, s, 30, "SC_755", targets=[])
    assert p.choose(s).kind == "end_turn"  # The reference deck alone cannot spend this discount.
    cannon = place(p, s, 31, "SC_753", CREATOR=98)
    assert p.choose(s).source == pylon.id
    cannon.tags["ZONE"] = "GRAVEYARD"
    engine = place(p, s, 32, "JAIL_718", "PLAY", CREATOR=98)
    assert p.choose(s).source == pylon.id
    engine.tags["SILENCED"] = "1"
    assert p.choose(s).kind == "end_turn"


def test_arrival_honors_empty_tutor_and_a_real_discounted_refresh(cards):
    p, s = variant(cards, "blood-dk", "HERO_11")
    s.opening_deck_entities[1] = {42}
    card = place(p, s, 30, "BE_EVENT_100", targets=[], COST=1)
    place(p, s, 42, "CORE_CS2_029", "DECK")
    assert p.choose(s).kind == "end_turn"
    s.entity(2).tags.update(RESOURCES="8", RESOURCES_USED="6")
    place(p, s, 31, "CS2_182")
    assert p.choose(s).source == card.id


def test_yogg_never_draws_five_from_one_or_zero_spell_stock(cards):
    p, s = variant(cards, "yogg-warrior", "HERO_01")
    s.opening_deck_entities[1] = {42}
    god = place(p, s, 30, "BE_009", "PLAY")
    power = place(p, s, 31, "BE_009t4", "SETASIDE")
    candidate = place(p, s, 42, "JAIL_503", "DECK")
    assert old_gods.ability_value(p, god, power, None, s)[0] < 0
    candidate.card_id = "SW_405"
    candidate.tags["CARDTYPE"] = "SPELL"
    assert old_gods.ability_value(p, god, power, None, s)[0] == 3


# Actual Decks.log lists. The Rogue summons from hand, while the Warlock
# uses Bat Mask to make Boars without any Dinomancer/N'Zoth recursion.
LOCAL_ROGUE = "AAEBAcrJBgTw5gLj0wSI2QeF6wcN9bsC3+MCx84D590D/u4D/+4DvYAEkZ8E958Et7ME9d0EracGwZcHAAA="
LOCAL_WARLOCK = "AAEBAd+qBgb40AKPggPtrAP9xAXQngat2QcMkMcCnakD0/kD9MYFhJ4GxKIG96MGibUGw7gGhJkHhp0HjdwHAAED+7AD/cQF0J4G/cQFzvEG/cQFAAA="


def test_local_rogue_orders_shambler_then_kobold_and_pulls_actual_hand_cards(cards):
    s, p = position("HERO_03", mana=5), Policy(cards)
    s.format_type = "FT_WILD"
    p.bind_deck(s, DATA_VERSION, LOCAL_ROGUE, field=True)
    kobold = place(p, s, 30, "LOOT_412", targets=[])
    ice = place(p, s, 31, "TID_078", targets=[])
    god = place(p, s, 32, "BE_017")
    assert p.choose(s).source == ice.id
    ice.tags["ZONE"] = "PLAY"
    s.options = [o for o in s.options if o.entity_id != ice.id]
    place(p, s, 33, "TID_078e", "PLAY", ATTACHED=2)
    kobold.tags["COST"] = "4"
    clean = p._play_value(kobold, s)[0]
    assert p.choose(s).source == kobold.id
    other = place(p, s, 34, "CS2_182", CREATOR=99)
    assert clean > p._play_value(kobold, s)[0] > 0
    other.tags["ZONE"] = "GRAVEYARD"
    god.tags["ZONE"] = "DECK"
    assert p.choose(s).kind == "end_turn"  # A real N'Zoth in deck cannot be pulled from hand.
    kobold.tags["ZONE"] = "PLAY"
    power = place(p, s, 35, "BE_017t4", "SETASIDE")
    assert wild_tactics.nzoth_ability_value(p, power, kobold, s)[0] < 0
    god.tags["ZONE"] = "HAND"
    assert "1个" in wild_tactics.nzoth_ability_value(p, power, kobold, s)[1]


def test_local_rogue_tutors_cannot_draw_its_three_minions_twice(cards):
    s, p = position("HERO_03", mana=5), Policy(cards)
    s.format_type = "FT_WILD"
    p.bind_deck(s, DATA_VERSION, LOCAL_ROGUE, field=True)
    shroud = place(p, s, 30, "WC_016", targets=[])
    two = p._play_value(shroud, s)[0]
    place(p, s, 31, "LOOT_412")
    place(p, s, 32, "TID_078")
    assert 0 < p._play_value(shroud, s)[0] < two
    place(p, s, 33, "BE_017")
    assert p.choose(s).kind == "end_turn"
    fishing = place(p, s, 34, "DMF_515", targets=[])
    assert p.choose(s).source == fishing.id  # The independent spell draw remains.


def test_local_boarlock_preserves_body_then_copies_and_cashes_in_real_deaths(cards):
    s, p = position("HERO_07", mana=10), Policy(cards)
    s.format_type = "FT_WILD"
    p.bind_deck(s, DATA_VERSION, LOCAL_WARLOCK, field=True)
    mask = place(p, s, 30, "DINO_402", targets=[32, 35])
    pact = place(p, s, 31, "LOOT_017", targets=[32])
    boar = place(p, s, 32, "SW_075", "PLAY")
    legendary = place(p, s, 35, "JAIL_509", "PLAY")
    assert p.choose(s).source == mask.id and p.choose(s).target == boar.id
    assert p._target_value(pact, boar, s)[0] < 0 and p._target_value(mask, legendary, s)[0] < 0
    open_board = p._target_value(mask, boar, s)[0]
    for eid in range(40, 45):
        place(p, s, eid, "JAIL_877", "PLAY")
    assert open_board > 0 > p._target_value(mask, boar, s)[0]
    for eid in range(40, 45):
        s.entity(eid).tags["ZONE"] = "GRAVEYARD"
    for eid in range(50, 59):
        place(p, s, eid, "SW_075", "PLAY")
        PowerParser(s).feed(f"D 12:00:00 GameState.DebugPrintPower() - TAG_CHANGE Entity={eid} tag=ZONE value=GRAVEYARD")
    s.entity(50).tags["DAMAGE"] = "1"  # Lethal damage on the same recorded death is not an additional Boar.
    assert wild_tactics._confirmed_deaths(s)["SW_075"] == 9
    assert p._target_value(pact, boar, s)[0] > 0  # The next death itself equips the sword.
