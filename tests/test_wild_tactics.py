import pytest

from lushi import wild_tactics
from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Entity, GameState, Option
from lushi.strategy_library import DATA_VERSION


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def position(cards, hero, mana=5):
    s = GameState()
    s.local_id, s.options_valid = 1, True
    s.game_type, s.format_type = "GT_RANKED", "FT_WILD"
    s.players = {1: 2, 2: 3}
    s.entity(2).tags.update(CURRENT_PLAYER="1", RESOURCES=str(mana))
    s.game.tags.update(TURN="7", STEP="MAIN_ACTION")
    s.options = [Option(0, "END_TURN")]
    for eid, cid, owner in ((10, hero, 1), (20, "HERO_01", 2)):
        s.entities[eid] = Entity(eid, cid, tags=dict(CARDTYPE="HERO", ZONE="PLAY", CONTROLLER=str(owner), HEALTH="30"))
    p = Policy(cards)
    p.bind_deck(s, DATA_VERSION, field=True)
    return p, s


def place(p, s, eid, cid, zone="HAND", owner=1, targets=None, **tags):
    entity = Entity(eid, cid, tags=dict(ZONE=zone, CONTROLLER=str(owner), **{k: str(v) for k, v in tags.items()}))
    s.entities[eid] = entity
    p.cards.enrich(s)
    if targets is not None:
        s.options.append(Option(len(s.options), "POWER", eid, targets=list(targets), has_targets=bool(targets)))
    return entity


def test_dk_plague_attacks_trade_but_do_not_certify_face_lethal(cards):
    p, s = position(cards, "HERO_11")
    s.entity(20).tags["HEALTH"] = "5"
    plague = place(p, s, 30, "JAIL_443", "PLAY", targets=[20, 40])
    place(p, s, 31, "CS2_008", targets=[20])
    place(p, s, 32, "CS2_231", "PLAY", targets=[20])
    place(p, s, 40, "CS2_182", "PLAY", owner=2)
    first = p.choose(s)
    assert first.source == 30 and first.target == 40
    assert max(a.score for a in p.last_candidates) < 1000
    plague.tags["SILENCED"] = "1"
    assert p.choose(s).target == 20
    assert any(a.source == 30 and a.target == 20 and a.score > 1000 for a in p.last_candidates)


def test_rainbow_dk_gets_rush_only_after_a_real_kill_with_room(cards):
    p, s = position(cards, "HERO_11")
    spell = place(p, s, 30, "RLK_018", targets=[40, 41])
    kill = place(p, s, 40, "CS2_182", "PLAY", owner=2, HEALTH=3)
    shield = place(p, s, 41, "CS2_182", "PLAY", owner=2, HEALTH=1, DIVINE_SHIELD=1)
    assert p.choose(s).target == kill.id
    open_value = p._target_value(spell, kill, s)[0]
    for eid in range(50, 57):
        place(p, s, eid, "JAIL_877", "PLAY")
    assert p._target_value(spell, kill, s)[0] == open_value - 7
    assert p._target_value(spell, shield, s)[0] < open_value - 7


def test_soul_feast_waits_for_actual_deaths_and_counts_hand_space(cards):
    p, s = position(cards, "HERO_10")
    feast = place(p, s, 30, "BT_427", targets=[])
    assert p.choose(s).kind == "end_turn"
    s.entity(2).tags["NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_TURN"] = "3"
    assert p.choose(s).source == feast.id
    for eid in range(40, 49):
        place(p, s, eid, "CS2_231")
    assert p.choose(s).kind == "end_turn"


def test_soul_feast_can_cause_lethal_fatigue_without_any_hand_overflow(cards):
    p, s = position(cards, "HERO_10")
    feast = place(p, s, 30, "BT_427", targets=[])
    s.entity(2).tags.update(NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_TURN="3", FATIGUE="1")
    place(p, s, 40, "CS2_231", "DECK")
    s.entity(10).tags["HEALTH"] = "5"
    assert p._play_value(feast, s)[0] <= -1000
    assert p.choose(s).kind == "end_turn"
    s.entity(10).tags["DIVINE_SHIELD"] = "1"
    assert p._play_value(feast, s)[0] > -1000


def test_moonbeam_with_spell_damage_applies_two_hits_through_one_shield(cards):
    p, s = position(cards, "HERO_06")
    spell = place(p, s, 30, "TID_001", targets=[20, 40])
    place(p, s, 31, "CS2_231", "PLAY", SPELLPOWER=2)
    target = place(p, s, 40, "CS2_182", "PLAY", owner=2, HEALTH=3, DIVINE_SHIELD=1)
    assert p.choose(s).target == 40
    assert "圣盾只挡第一段" in p._target_value(spell, target, s)[1]
    target.tags["ZONE"] = "GRAVEYARD"
    s.options[-1].targets = [20]
    s.entity(20).tags.update(HEALTH="4", DIVINE_SHIELD="1")
    assert p._target_value(spell, s.entity(20), s)[0] < 1000
    s.entity(20).tags["DIVINE_SHIELD"] = "0"
    assert p.choose(s).score > 1000


def test_druid_freezes_imminent_damage_or_amplifies_hand_burn(cards):
    p, s = position(cards, "HERO_06")
    spell = place(p, s, 30, "VAC_428", targets=[40, 41])
    friend = place(p, s, 40, "CS2_182", "PLAY")
    enemy = place(p, s, 41, "CS2_182", "PLAY", owner=2, ATK=13)
    place(p, s, 50, "TID_001")
    s.entity(10).tags["HEALTH"] = "11"
    assert p.choose(s).target == enemy.id
    enemy.tags["FROZEN"] = "1"
    assert p.choose(s).target == friend.id
    assert p._target_value(spell, enemy, s)[0] < 0


def test_highlander_hunter_poison_wave_requires_active_dreadscale(cards):
    p, s = position(cards, "HERO_05")
    bloom = place(p, s, 30, "WC_007", targets=[40, 41])
    dreadscale = place(p, s, 40, "WON_025", "PLAY")
    place(p, s, 41, "JAM_001", "PLAY")
    enemy = place(p, s, 50, "CS2_182", "PLAY", owner=2)
    shield = place(p, s, 51, "CS2_182", "PLAY", owner=2, DIVINE_SHIELD=1)
    assert p.choose(s).target == dreadscale.id
    value = p._target_value(bloom, dreadscale, s)[0]
    shield.tags["DIVINE_SHIELD"] = "0"
    assert p._target_value(bloom, dreadscale, s)[0] > value
    enemy.tags["IMMUNE"] = "1"
    shield.tags["DORMANT"] = "1"
    assert p.choose(s).kind == "end_turn"
    enemy.tags["IMMUNE"] = "0"
    dreadscale.tags["SILENCED"] = "1"
    assert p.choose(s).kind == "end_turn"


def test_exodia_mage_buys_a_turn_and_uses_finale_with_hand_room(cards):
    p, s = position(cards, "HERO_08", mana=3)
    ice = place(p, s, 30, "EX1_295", targets=[])
    finale = place(p, s, 31, "ETC_206", targets=[])
    place(p, s, 40, "CS2_182", "PLAY", owner=2, ATK=12)
    s.entity(10).tags["HEALTH"] = "8"
    assert p.choose(s).source == ice.id
    s.entity(2).tags["RESOURCES_USED"] = "1"
    assert p._play_value(finale, s)[0] > 10
    for eid in range(50, 58):
        place(p, s, eid, "CS2_231")
    assert p._play_value(finale, s)[0] < 5


@pytest.mark.parametrize("cid,base", [("VAC_419", 4), ("WON_062", 3)])
def test_shadow_priest_checks_both_attendants_and_survival_before_face_burn(cards, cid, base):
    p, s = position(cards, "HERO_09")
    spell = place(p, s, 30, cid, targets=[])
    place(p, s, 40, "SW_446", "PLAY")
    aura = place(p, s, 41, "SW_446", "PLAY", owner=2)
    s.entity(10).tags["HEALTH"] = str(base + 2)
    s.entity(20).tags["HEALTH"] = str(base + 1)
    assert p.choose(s).kind == "end_turn"
    aura.tags["SILENCED"] = "1"
    assert p.choose(s).score > 1000
    s.entity(20).tags["IMMUNE"] = "1"
    assert p._play_value(spell, s)[0] < 1000


def test_rogue_leaves_room_for_illusionist_and_checks_combo(cards):
    p, s = position(cards, "HERO_03")
    sketchy = place(p, s, 30, "SW_405", targets=[])
    for eid in range(40, 49):
        place(p, s, eid, "CS2_231")
    place(p, s, 61, "RLK_217", "DECK")
    assert p.choose(s).kind == "end_turn"
    s.entity(48).tags["ZONE"] = "GRAVEYARD"
    assert p.choose(s).source == sketchy.id
    s.entity(61).card_id = "CS2_231"
    assert p.choose(s).kind == "end_turn"
    fishing = place(p, s, 62, "TSC_916")
    value = p._play_value(fishing, s)[0]
    s.entity(2).tags["NUM_CARDS_PLAYED_THIS_TURN"] = "1"
    assert p._play_value(fishing, s)[0] > value


def test_shudder_shaman_transforms_enemy_deathrattles_before_killing_them(cards):
    p, s = position(cards, "HERO_02")
    devolve = place(p, s, 30, "CFM_696", targets=[])
    place(p, s, 40, "CS2_231", "PLAY", owner=2)
    assert p.choose(s).kind == "end_turn"
    boar = place(p, s, 41, "SW_075", "PLAY", owner=2)
    assert p.choose(s).source == devolve.id
    boar.tags["SILENCED"] = "1"
    assert p.choose(s).kind == "end_turn"


def test_boarlock_can_sacrifice_friendly_boar_but_never_uses_reversed_heal(cards):
    p, s = position(cards, "HERO_07")
    pact = place(p, s, 30, "LOOT_017", targets=[40, 41])
    boar = place(p, s, 40, "SW_075", "PLAY")
    other = place(p, s, 41, "CS2_182", "PLAY")
    action = p.choose(s)
    assert action.source == pact.id and action.target == boar.id and action.score < 1000
    assert "十只" in action.reason
    assert p._target_value(pact, other, s)[0] < 0
    s.entity(2).tags["HEALING_DOES_DAMAGE"] = "1"
    assert p.choose(s).kind == "end_turn"


def test_boarlock_trades_for_death_and_only_refreshes_sword_after_ten_real_deaths(cards):
    p, s = position(cards, "HERO_07")
    place(p, s, 30, "CS3_002", targets=[40])
    boar = place(p, s, 40, "SW_075", "PLAY", targets=[50])
    trigger = place(p, s, 45, "BE_017t4", "SETASIDE")
    place(p, s, 50, "CS2_182", "PLAY", owner=2, ATK=7)
    for eid in range(60, 70):
        place(p, s, eid, "SW_075", "GRAVEYARD", HEALTH=1, DAMAGE=1)
    tenth = s.entity(69)
    tenth.tags["DAMAGE"] = "0"  # Merely discarded or burned.
    assert wild_tactics.nzoth_ability_value(p, trigger, boar, s)[0] < 0
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("attack", 40, 50)
    tenth.tags["DAMAGE"] = "1"
    assert wild_tactics.nzoth_ability_value(p, trigger, boar, s)[0] > 20
    sword = place(p, s, 71, "SW_075t", "PLAY", DURABILITY=3)
    assert wild_tactics.nzoth_ability_value(p, trigger, boar, s)[0] < 0
    sword.tags["DAMAGE"] = "2"
    assert wild_tactics.nzoth_ability_value(p, trigger, boar, s)[0] > 0


def test_discard_minion_uses_known_draw_payoff_and_real_hand_room(cards):
    p, s = position(cards, "HERO_07")
    mystic = place(p, s, 30, "CATA_490", targets=[40, 41])
    fuel = place(p, s, 40, "WW_441")
    place(p, s, 41, "CS2_182")
    assert p.choose(s).target == fuel.id
    loose = p._target_value(mystic, fuel, s)[0]
    for eid in range(50, 57):
        place(p, s, eid, "CS2_231")
    assert p._target_value(mystic, fuel, s)[0] < loose


def test_brigand_lands_free_only_for_another_legal_pirate_and_two_slots(cards):
    p, s = position(cards, "HERO_01")
    brigand = place(p, s, 30, "DRG_056", targets=[])
    pirate = place(p, s, 31, "CAP_107", targets=[])
    assert p.choose(s).source == pirate.id
    s.options[-1].error = "REQ_NOT_EXHAUSTED"
    assert p.choose(s).source == brigand.id
    s.options[-1].error = "NONE"
    for eid in range(40, 46):
        place(p, s, eid, "JAIL_877", "PLAY")
    assert wild_tactics.play_value(p, brigand, s) is None


def test_legally_offered_nzoth_skills_respect_space_and_deathrattles(cards):
    p, s = position(cards, "HERO_03")
    god = place(p, s, 30, "BE_017", "PLAY")
    trigger = place(p, s, 31, "BE_017t4", "SETASIDE")
    muster = place(p, s, 32, "BE_017t5", "SETASIDE")
    illusionist = place(p, s, 40, "RLK_217", "PLAY")
    boar = place(p, s, 41, "SW_075", "PLAY")
    place(p, s, 42, "UNG_830", "GRAVEYARD")  # A discarded minion need never have died.
    options = [Option(0, "SUB", trigger.id, targets=[40, 41], has_targets=True), Option(1, "SUB", muster.id)]
    s.options.append(Option(1, "POWER", god.id, subs=options))
    action = p.choose(s)
    assert (action.kind, action.sub_index, action.target) == ("titan", 0, illusionist.id)
    assert wild_tactics.nzoth_ability_value(p, trigger, boar, s)[0] < 0
    assert wild_tactics.nzoth_ability_value(p, muster, None, s)[0] < 0
    for eid in range(50, 54):
        place(p, s, eid, "JAIL_877", "PLAY")
    assert wild_tactics.nzoth_ability_value(p, muster, None, s)[0] < 0
    illusionist.tags["SILENCED"] = "1"
    assert p.choose(s).kind == "end_turn"


def test_wild_policy_does_not_leak_to_arena_other_class_or_unreviewed_patch(cards):
    p, s = position(cards, "HERO_10")
    feast = place(p, s, 30, "BT_427", targets=[])
    s.game_type = "GT_ARENA"
    assert wild_tactics.play_value(p, feast, s) is None
    s.game_type = "GT_RANKED"
    s.entity(10).card_id = "HERO_05"
    assert wild_tactics.play_value(p, feast, s) is None
    s.entity(10).card_id = "HERO_10"
    p.bind_deck(s, DATA_VERSION + 1, field=True)
    assert p.tactics is None
