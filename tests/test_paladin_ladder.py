import pytest

from lushi import paladin
from lushi.cards import Cards
from lushi.policy import Policy
from lushi.state import Choice, Option
from lushi.strategy_library import CTA_PALADIN, DATA_VERSION, PURE_PALADIN, guides_for
from test_strategy_library import add, position


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def ladder(cards, family, *, local=False, mana=5):
    fmt = "FT_WILD" if family == "cta-paladin" else "FT_STANDARD"
    if local:
        guide = CTA_PALADIN if fmt == "FT_WILD" else PURE_PALADIN
    else:
        guide = next(g for g in guides_for(fmt, "PALADIN", field=True) if g.study and g.family == family)
    state = position("HERO_04", mana=mana)
    state.format_type = fmt
    policy = Policy(cards)
    policy.bind_deck(state, DATA_VERSION, guide.code, field=True)
    assert policy.study.family == family
    return state, policy


@pytest.mark.parametrize("family,local,offered,kept", [
    ("pure-paladin", True, ("TLC_438", "END_011", "JAIL_327", "JAIL_516"), (0, 2, 3)),
    ("pure-paladin", False, ("END_011", "JAIL_327", "JAIL_516", "JAIL_397"), (0, 1, 2)),
    ("pure-paladin", False, ("JAIL_516", "EDR_259", "JAIL_397"), ()),
    ("holy-paladin", False, ("END_011", "EDR_856", "BE_143"), (0, 1)),
    ("holy-paladin", False, ("BE_143", "EDR_856", "BE_183"), ()),
    ("cta-paladin", True, ("AV_137", "ETC_318", "WW_336"), (0, 1)),
    ("cta-paladin", False, ("AV_137", "LOOT_093", "ETC_318"), (0, 1)),
])
def test_class_family_opening(cards, family, local, offered, kept):
    state, policy = ladder(cards, family, local=local)
    ids = [add(state, 40 + i, cid).id for i, cid in enumerate(offered)]
    choice = Choice(0, "me", "MULLIGAN", entities=ids)
    assert policy.mulligan(state, choice) == [eid for i, eid in enumerate(ids) if i not in kept]


@pytest.mark.parametrize("local", (False, True))
def test_reinforcement_aura_or_sentry_follows_actual_pressure(cards, local):
    state, policy = ladder(cards, "pure-paladin", local=local, mana=3)
    sentry = add(state, 32, "JAIL_035")
    aura = add(state, 33, "JAIL_327")
    for i in range(6):
        add(state, 40 + i, "", zone="DECK", legal=False)
    assert policy.choose(state).source == aura.id
    state.entity(10).tags["HEALTH"] = "7"
    add(state, 60, "CS2_179", zone="PLAY", owner=2, legal=False, ATK="8")
    assert policy.choose(state).source == sentry.id
    assert "优先留下嘲讽" in policy.last_candidates[0].reason


def test_holy_aura_order_and_reserved_board_space(cards):
    state, policy = ladder(cards, "holy-paladin", mana=5)
    aura = add(state, 30, "BE_146")
    spell = add(state, 31, "MEND_802")
    assert policy.choose(state).source == aura.id
    assert "休养" in policy.last_candidates[0].reason
    for i in range(5):
        add(state, 50 + i, "JAIL_328", zone="PLAY", legal=False)
    assert policy.choose(state).source == spell.id
    assert "誓缚光环" not in policy.last_candidates[0].reason
    aura.tags["ZONE"] = "SECRET"
    state.entities[50].tags["ZONE"] = "GRAVEYARD"
    assert policy.choose(state).source == spell.id
    assert "圣盾士兵" in policy.last_candidates[0].reason


def test_holy_aura_does_not_delay_lethal_consecration(cards):
    state, policy = ladder(cards, "holy-paladin", mana=6)
    add(state, 30, "BE_146")
    spell = add(state, 31, "CORE_CS2_093")
    state.entity(20).tags["HEALTH"] = "2"
    action = policy.choose(state)
    assert action.source == spell.id and action.score >= 1000


def test_vama_checks_actual_minion_class_on_both_sides(cards):
    state, policy = ladder(cards, "pure-paladin", mana=9)
    vama = add(state, 30, "JAIL_118")
    add(state, 40, "END_010", zone="PLAY", legal=False)  # Paladin / Druid
    add(state, 41, "JAIL_035", zone="PLAY", owner=2, legal=False)
    enemy = add(state, 42, "CS2_179", zone="PLAY", owner=2, legal=False, DIVINE_SHIELD="1", IMMUNE="1")
    attacker = add(state, 43, "CS2_182", zone="PLAY", targets=[20])
    add(state, 44, "CS2_179", zone="PLAY", owner=2, legal=False, DORMANT="1")
    cards.enrich(state)
    score, reason = policy._play_value(vama, state)
    assert "敌方1个" in reason and "己方最多损失1个" in reason
    assert policy.choose(state).source == attacker.id
    enemy.tags["CLASS"] = "PALADIN"
    assert policy._play_value(vama, state)[0] < score


def test_halls_only_claims_face_damage_with_no_other_targets(cards):
    state, policy = ladder(cards, "holy-paladin", mana=8)
    halls = add(state, 30, "BE_183")
    ursol = add(state, 31, "EDR_259")
    add(state, 50, "CORE_EX1_012", zone="PLAY", legal=False, SPELLPOWER="2")
    cards.enrich(state)
    state.entity(20).tags["HEALTH"] = "9"
    assert policy._play_value(halls, state)[0] < 1000  # ImmuneToSpellpower
    state.entity(20).tags["HEALTH"] = "8"
    assert policy._play_value(halls, state)[0] >= 1000
    assert policy._play_value(ursol, state)[0] >= 1000
    enemy = add(state, 51, "CS2_179", zone="PLAY", owner=2, legal=False)
    cards.enrich(state)
    assert policy._play_value(halls, state)[0] < 1000
    assert policy._play_value(ursol, state)[0] < 1000
    enemy.tags["ZONE"] = "GRAVEYARD"
    state.entity(2).tags["HEALING_DOES_DAMAGE"] = "1"
    assert policy._play_value(ursol, state)[0] < 0


def test_boogie_down_uses_real_one_drops_and_finale(cards):
    state, policy = ladder(cards, "cta-paladin", mana=4)
    dance = add(state, 30, "ETC_318")
    secret = add(state, 31, "DMF_236")
    for i in range(3):
        add(state, 40 + i, "", zone="DECK", legal=False)
    state.opening_deck_entities[1] = {30, 31, 40, 41, 42}
    assert policy.choose(state).source == secret.id
    assert "压轴" in policy.last_candidates[0].reason
    state.entity(2).tags["RESOURCES_USED"] = "1"
    state.options = [Option(0, "END_TURN"), Option(1, "POWER", dance.id)]
    assert "最多拉出3个" in policy.choose(state).reason
    for i in range(5):
        add(state, 50 + i, "JAIL_328", zone="PLAY", legal=False)
    cards.enrich(state)
    assert "最多拉出2个" in policy._play_value(dance, state)[1]
    for i in range(3):
        state.entities[40 + i].tags["ZONE"] = "SETASIDE"
    assert paladin.ladder_play_value(policy, dance, state)[0] < 0


def test_showdown_respects_razorscale_and_board_space(cards):
    state, policy = ladder(cards, "cta-paladin", local=True, mana=3)
    showdown = add(state, 30, "WW_051")
    add(state, 31, "WW_336", COST="2")
    floor = add(state, 50, "TTN_924", zone="PLAY", owner=2, legal=False)
    for i in range(4):
        add(state, 51 + i, "JAIL_328", zone="PLAY", owner=2, legal=False)
    cards.enrich(state)
    assert "缺少可衔接" in policy._play_value(showdown, state)[1]
    floor.tags["SILENCED"] = "1"
    assert "计入棱彩光束减费" in policy._play_value(showdown, state)[1]
    for i in range(7):
        add(state, 60 + i, "JAIL_328", zone="PLAY", legal=False)
    cards.enrich(state)
    assert policy._play_value(showdown, state)[0] < 0


def test_crusader_aura_before_high_attack_preserves_direct_lethal(cards):
    state, policy = ladder(cards, "cta-paladin", local=True, mana=4)
    aura = add(state, 30, "LEG_TTN_908")
    crab = add(state, 40, "YOP_031", zone="PLAY", targets=[20], ATK="8")
    action = policy.choose(state)
    assert action.source == aura.id and "风怒" in action.reason
    state.entity(20).tags["HEALTH"] = "8"
    action = policy.choose(state)
    assert action.source == crab.id and action.kind == "attack" and action.score >= 1000
