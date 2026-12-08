import pytest

from lushi import standard_tactics
from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Option
from lushi.strategy_library import DATA_VERSION, guides_for
from test_strategy_library import add, position


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def standard(cards, hero, mana):
    s = position(hero, mana=mana)
    guide = next(g for g in guides_for("FT_STANDARD", cards.get(hero)["cardClass"], field=True) if g.study)
    p = Policy(cards)
    p.bind_deck(s, DATA_VERSION, guide.code, field=True)
    assert p.tactics is standard_tactics and p.study
    return p, s


def test_blood_fiend_counts_corpses_shield_and_both_boards(cards):
    p, s = standard(cards, "HERO_11", 4)
    fiend = add(s, 30, "BE_283")
    add(s, 31, "CS2_182")
    for eid in (40, 41):
        add(s, eid, "CS2_182", zone="PLAY", owner=2, legal=False, HEALTH="4")
    s.entity(2).tags["CORPSES"] = "4"
    assert p.choose(s).source == fiend.id
    strong = p._play_value(fiend, s)[0]
    s.entity(2).tags["CORPSES"] = "3"
    assert p._play_value(fiend, s)[0] < strong
    s.entity(2).tags["CORPSES"] = "9"
    assert p._play_value(fiend, s)[0] == strong
    s.entity(40).tags["DIVINE_SHIELD"] = "1"
    assert p._play_value(fiend, s)[0] < strong
    s.entity(40).tags["DIVINE_SHIELD"] = "0"
    for eid in (40, 41):
        s.entity(eid).tags["CONTROLLER"] = "1"
    assert p.choose(s).source == 31


def test_outcast_and_delayed_sigil_do_not_share_damage(cards):
    p, s = standard(cards, "HERO_10", 2)
    sigil = add(s, 30, "FIR_902", ZONE_POSITION="1")
    blast = add(s, 31, "JAIL_892", targets=(20,), ZONE_POSITION="2")
    s.entity(20).tags["HEALTH"] = "4"
    action = p.choose(s)
    assert (action.source, action.target) == (blast.id, 20) and action.score >= 1000
    assert p.damage(sigil, s) == 0
    s.entity(20).tags["DIVINE_SHIELD"] = "1"
    assert p._target_value(blast, s.entity(20), s)[0] < 1000
    s.entity(20).tags["DIVINE_SHIELD"] = "0"
    add(s, 32, "TLC_249", legal=False, ZONE_POSITION="3")
    assert p._target_value(blast, s.entity(20), s)[0] < 1000
    s.entity(31).tags["ZONE_POSITION"] = "0"
    assert p._target_value(blast, s.entity(20), s)[0] < 1000


def test_chef_druid_buffs_the_beast_before_playing_it(cards):
    p, s = standard(cards, "HERO_06", 5)
    buff = add(s, 30, "BE_208")
    bear = add(s, 31, "BE_855")
    add(s, 32, "", zone="DECK", legal=False)
    assert p.choose(s).source == buff.id
    with_beast = p._play_value(buff, s)[0]
    bear.tags["CONTROLLER"] = "2"
    assert p._play_value(buff, s)[0] < with_beast


def test_mech_hunter_random_removal_evaluates_active_mech(cards):
    p, s = standard(cards, "HERO_05", 5)
    bomb = add(s, 30, "BE_554")
    add(s, 31, "CS2_182")
    mech = add(s, 40, "BE_207", zone="PLAY", legal=False)
    for eid in (50, 51):
        add(s, eid, "CS2_182", zone="PLAY", owner=2, legal=False, ATK="6", HEALTH="8")
    assert p.choose(s).source == bomb.id
    twice = p._play_value(bomb, s)[0]
    mech.tags["DORMANT"] = "1"
    once = p._play_value(bomb, s)[0]
    assert twice > once
    mech.tags.update(DORMANT="0", ZONE="HAND")
    assert p._play_value(bomb, s)[0] == once
    s.entity(50).tags["REBORN"] = "1"
    mech.tags["ZONE"] = "PLAY"
    assert p._play_value(bomb, s)[0] < twice


def test_burn_mage_generates_then_discounts_only_actual_created_cards(cards):
    p, s = standard(cards, "HERO_08", 4)
    wand = add(s, 30, "JAIL_312")
    tale = add(s, 31, "TLC_364")
    assert p.choose(s).source == wand.id
    assert p._play_value(tale, s)[0] < 0
    wand.tags["ZONE"] = "GRAVEYARD"
    for eid in (40, 41, 42):
        add(s, eid, "EX1_277", legal=False, CREATOR="30")
    assert p.choose(s).source == tale.id
    after_wand = p._play_value(tale, s)[0]
    s.entity(40).tags["COST"] = "0"
    s.entity(41).tags["CREATOR"] = "0"
    assert p._play_value(tale, s)[0] < after_wand


def test_quest_priest_copies_reborn_only_with_room(cards):
    p, s = standard(cards, "HERO_09", 3)
    priest = add(s, 30, "CAP_804", targets=(40, 41))
    add(s, 40, "JAIL_912", zone="PLAY", legal=False, REBORN="1")
    add(s, 41, "CS2_182", zone="PLAY", legal=False)
    assert (p.choose(s).source, p.choose(s).target) == (priest.id, 40)
    for eid in range(50, 54):
        add(s, eid, "CS2_231", zone="PLAY", legal=False)
    assert p.choose(s).target == 41


def test_sentence_needs_a_graveyard_payoff_or_quest_completion(cards):
    p, s = standard(cards, "HERO_09", 1)
    sentence = add(s, 30, "JAIL_940")
    add(s, 40, "JAIL_912", zone="GRAVEYARD", legal=False)
    s.entity(2).tags["NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME"] = "0"
    assert p.choose(s).kind == "end_turn"
    s.entity(2).tags["NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME"] = "1"
    assert p.choose(s).kind == "end_turn"
    s.entity(40).tags["NUM_TURNS_IN_PLAY"] = "1"
    assert p.choose(s).source == sentence.id
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = "1"
    assert p.choose(s).kind == "end_turn"
    s.entity(2).tags.update(HEALING_DOES_DAMAGE="0", NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME="0")
    add(s, 50, "TLC_817t2", zone="SECRET", legal=False, QUEST_PROGRESS="5")
    assert p.choose(s).source == sentence.id


def test_aya_rogue_does_not_coin_for_a_weapon_that_loses_the_same_discount(cards):
    p, s = standard(cards, "HERO_03", 1)
    coin = add(s, 30, "GAME_005")
    add(s, 31, "JAIL_503", legal=False, COST="2")
    assert p.choose(s).kind == "end_turn"
    add(s, 32, "JAIL_720", legal=False)
    assert p.choose(s).source == coin.id
    s.entity(32).tags["ZONE"] = "GRAVEYARD"
    coin.card_id = "JAIL_504t2"
    add(s, 40, "CS2_182", zone="PLAY", owner=2, legal=False, ATK="5", HEALTH="2")
    assert p.choose(s).source == coin.id


def test_zee_shaman_opens_with_wailing_vapor_before_its_elemental(cards):
    p, s = standard(cards, "HERO_02", 6)
    vapor = add(s, 30, "CORE_WC_042")
    dragon = add(s, 31, "TLC_482")
    assert p.choose(s).source == vapor.id
    add(s, 40, "JAIL_850", zone="PLAY", legal=False)
    assert p.choose(s).source == dragon.id
    s.entity(40).tags["SILENCED"] = "1"
    assert p.choose(s).source == vapor.id
    for eid in range(50, 53):
        add(s, eid, "CS2_231", zone="PLAY", legal=False)
    assert p.choose(s).source == dragon.id  # Keep three slots for its body and both Embers.


def test_warlock_spire_activation_uses_hand_size_and_free_slot(cards):
    p, s = standard(cards, "HERO_07", 0)
    spire = add(s, 40, "JAIL_511", zone="PLAY")
    for eid in range(50, 55):
        add(s, eid, "CATA_190h", legal=False)
    add(s, 60, "CS2_182", zone="PLAY", owner=2, legal=False)
    action = p.choose(s)
    assert action.kind == "location" and action.source == spire.id and "5/5" in action.reason
    s.options[1] = Option(1, "POWER", spire.id, error="REQ_LOCATION_COOLDOWN")
    assert p.choose(s).kind == "end_turn"
    s.options[1] = Option(1, "POWER", spire.id)
    for eid in range(70, 76):
        add(s, eid, "CS2_231", zone="PLAY", legal=False)
    assert p.choose(s).kind == "end_turn"


def test_warrior_gunners_count_active_shooters_and_location_slots(cards):
    p, s = standard(cards, "HERO_01", 5)
    captain = add(s, 30, "CAP_106")
    add(s, 31, "CS2_182")
    gunner = add(s, 40, "CAP_107t", zone="PLAY", legal=False)
    selected = p.choose(s)
    assert selected.source == captain.id and "开火5次" in selected.reason
    gunner.tags["SILENCED"] = "1"
    assert "开火4次" in p._play_value(captain, s)[1]
    for eid in range(50, 55):
        add(s, eid, "BE_561", zone="PLAY", legal=False)
    cards.enrich(s)
    assert "召唤0个" in p._play_value(captain, s)[1]


@pytest.mark.parametrize("mode,fmt,hero,owner", [
    ("GT_ARENA", "FT_WILD", "HERO_01", 1), ("GT_RANKED", "FT_WILD", "HERO_01", 1),
    ("GT_RANKED", "FT_STANDARD", "HERO_09", 1), ("GT_RANKED", "FT_STANDARD", "HERO_01", 2),
])
def test_standard_tactics_stay_in_mode_class_and_controller(cards, mode, fmt, hero, owner):
    p, s = Policy(cards), position(hero)
    s.game_type, s.format_type = mode, fmt
    captain = add(s, 30, "CAP_106", owner=owner)
    cards.enrich(s)
    assert standard_tactics.play_value(p, captain, s) is None
