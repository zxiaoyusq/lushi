from datetime import date, datetime
from types import SimpleNamespace

import pytest

from lushi.cards import Cards, decode_deck
from lushi.config import Config, decks, decks_for_mode
from lushi.draft import DraftAdvisor
from lushi.engine import Engine
from lushi.logs import client_data_version, queued_deck_code
from lushi import paladin
from lushi.policy import Policy
from lushi.replay import replay
from lushi.state import Choice, Entity, GameState, Option
from lushi.strategy_library import (CLASS_NAMES, CTA_PALADIN, DATA_VERSION, PAIRED_KEEPS, PURE_PALADIN,
                                    STANDARD_GUIDES, arena_plan, guides_for, identify_deck, observed_opponent, snapshot_applies)
from tools.strategy_results import summarize


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


GUIDES = {guide.key: guide for guide in STANDARD_GUIDES}


def position(hero="HERO_01", opponent="HERO_01", mana=5):
    state = GameState()
    state.created, state.local_id, state.options_valid = True, 1, True
    state.game_type, state.format_type = "GT_RANKED", "FT_STANDARD"
    state.players = {1: 2, 2: 3}
    state.entity(2).tags.update(CURRENT_PLAYER="1", RESOURCES=str(mana))
    state.game.tags.update(TURN="5", STEP="MAIN_ACTION")
    for eid, cid, owner in ((10, hero, "1"), (20, opponent, "2")):
        state.entities[eid] = Entity(eid, cid, tags=dict(CARDTYPE="HERO", ZONE="PLAY", CONTROLLER=owner, HEALTH="30"))
    state.options = [Option(0, "END_TURN")]
    return state


def add(state, eid, cid, *, zone="HAND", owner=1, targets=(), legal=True, **tags):
    entity = Entity(eid, cid, tags=dict(ZONE=zone, CONTROLLER=str(owner), **tags))
    state.entities[eid] = entity
    if legal:
        state.options.append(Option(len(state.options), "POWER", eid, targets=list(targets), has_targets=bool(targets)))
    return entity


@pytest.mark.parametrize("guide", guides_for("FT_WILD"), ids=lambda g: g.key)
def test_wild_decks_match_only_their_own_format_and_class(cards, guide):
    assert identify_deck(cards, guide.code, guide.hero, DATA_VERSION, "FT_WILD") == guide
    assert identify_deck(cards, guide.code, guide.hero, DATA_VERSION, "FT_STANDARD") is None
    assert all(g.hero == guide.hero for g in guides_for("FT_WILD", guide.hero))
    assert set(guide.openers.split()) <= {c["id"] for c in cards.deck(guide.code)}
    size = sum(c["count"] for c in cards.deck(guide.code))
    assert size in (30, 40)


def test_pure_holy_cta_and_arena_are_different_paladin_plans(cards):
    p, s = Policy(cards), position("HERO_04")
    assert len(guides_for("FT_STANDARD", "PALADIN")) == len(guides_for("FT_WILD", "PALADIN")) == 2
    assert decode_deck(PURE_PALADIN.code)["sideboards"] == [(126618, 1, 126621)]
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    assert p.guide == PURE_PALADIN and p.paladin_deck["JAIL_328"] == 10 and sum(p.paladin_deck.values()) == 40
    p.bind_deck(s, DATA_VERSION, GUIDES["amitut-holy-paladin-2"].code)
    assert p.style == "control" and p.paladin_deck is None
    s.format_type = "FT_WILD"
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    assert p.guide is None
    p.bind_deck(s, DATA_VERSION, CTA_PALADIN.code)
    assert p.guide == CTA_PALADIN and sum(p.paladin_deck.values()) == 30
    s.game_type = "GT_ARENA"  # Real Arena sessions also say FT_WILD.
    p.bind_deck(s, DATA_VERSION, CTA_PALADIN.code, ["CORE_ICC_038"], "PALADIN")
    assert p.guide is None and p.paladin_deck is None and "竞技场" in p.profile_name
    assert observed_opponent("PALADIN", {"JAIL_035", "JAIL_327"}) == PURE_PALADIN
    assert observed_opponent("PALADIN", {"JAIL_035", "JAIL_327"}, "FT_WILD") is None


def test_neutral_commander_selection_disables_pure(cards):
    from base64 import b64decode, b64encode
    def varint(n):
        result = bytearray()
        while n >= 128:
            result.append((n & 127) | 128)
            n >>= 7
        result.append(n)
        return result
    raw = b64decode(PURE_PALADIN.code)
    new = raw.replace(varint(126618), varint(cards.get("YOP_031")["dbfId"]))
    assert new != raw
    assert identify_deck(cards, b64encode(new).decode(), "PALADIN", DATA_VERSION) is None
    assert identify_deck(cards, b64encode(raw[:-1]).decode(), "PALADIN", DATA_VERSION) is None


@pytest.mark.parametrize("offered,keep", [
    (["JAIL_035", "JAIL_035", "TIME_009"], [30]),
    (["JAIL_035", "JAIL_327", "CATA_479"], [30]),
    (["JAIL_035", "JAIL_327", "CATA_479", "TIME_009"], [30, 31, 32]),
    (["TLC_438", "END_011", "CATA_479"], [30, 32]),
    (["END_011", "CATA_479", "TIME_009"], [30, 31]),
])
def test_pure_mulligan_by_curve_and_coin(cards, offered, keep):
    s, p = position("HERO_04"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    ids = [add(s, 30 + i, cid).id for i, cid in enumerate(offered)]
    choice = Choice(2, "me", "MULLIGAN", entities=ids)
    assert p.mulligan(s, choice) == [eid for eid in ids if eid not in keep]


def test_recorded_four_mana_manifest_clears_three_and_needs_active_aura(cards):
    s, p = position("HERO_04", mana=4), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    manifest = add(s, 30, "TIME_019")
    add(s, 31, "CATA_472")
    for n, cid in enumerate(("CORE_BT_351", "CORE_EX1_506", "CORE_ULD_191")):
        add(s, 40+n, cid, zone="PLAY", owner=2, legal=False, HEALTH="2")
    aura = add(s, 50, "END_011", zone="SECRET", legal=False, PALADIN_AURA="1")
    assert p.choose(s).source == 30 and p.damage(manifest, s) == 3
    for zone in ("HAND", "GRAVEYARD", "DECK"):
        aura.tags["ZONE"] = zone
        assert p.damage(manifest, s) == 0 and p.choose(s).source != 30
    aura.tags.update(ZONE="SECRET", CONTROLLER="2")
    assert p.damage(manifest, s) == 0
    aura.tags["CONTROLLER"] = "1"
    manifest.tags["POWERED_UP"] = "0"
    assert p.damage(manifest, s) == 0


def test_aura_before_manifest_and_no_face_damage_through_immune(cards):
    s, p = position("HERO_04", mana=6), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    aura = add(s, 30, "END_011")
    add(s, 31, "TIME_019")
    s.entity(20).tags["HEALTH"] = "3"
    assert p.choose(s).source == 30
    aura.tags["ZONE"] = "SECRET"
    assert p.choose(s).source == 31 and p.last_candidates[0].score >= 1000
    s.entity(20).tags["IMMUNE"] = "1"
    assert p.choose(s).score < 1000


def test_sentry_counts_open_slots_and_live_purity(cards):
    s, p = position("HERO_04"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    sentry = add(s, 30, "JAIL_035", POWERED_UP="1")
    for i in range(4):
        add(s, 40+i, "JAIL_328", zone="PLAY", legal=False)
    add(s, 45, "BE_561", zone="PLAY", legal=False)
    p.cards.enrich(s)
    assert "额外召唤1个" in p._play_value(sentry, s)[1]
    sentry.tags["POWERED_UP"] = "0"
    assert "额外召唤0个" in p._play_value(sentry, s)[1]
    del sentry.tags["POWERED_UP"]
    add(s, 61, "YOP_031", zone="DECK", legal=False)
    assert "额外召唤0个" in p._play_value(sentry, s)[1]


def test_recruit_and_fish_respect_the_actual_deck_pool(cards):
    s, p = position("HERO_04"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    fish = add(s, 30, "TLC_438")
    recruiter = add(s, 31, "JAIL_516")
    add(s, 40, "JAIL_328", zone="DECK", legal=False)
    add(s, 41, "END_011", zone="HAND", legal=False)
    add(s, 42, "END_011", zone="GRAVEYARD", legal=False)
    add(s, 43, "", zone="DECK", legal=False)
    s.opening_deck_entities[1] = {30, 31, 40, 41, 42, 43}
    p.cards.enrich(s)
    assert paladin.remaining_targets(p, s, {"END_011"}) == 0
    assert "加速光环" not in p._play_value(fish, s)[1]
    assert "最多拉出2个" in p._play_value(recruiter, s)[1]
    s.entities[43].tags["ZONE"] = "SETASIDE"
    assert "最多拉出1个" in p._play_value(recruiter, s)[1]


def test_split_flight_only_joins_matching_halves(cards):
    s, p = position("HERO_04", mana=6), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    left = add(s, 30, "CATA_479t", CREATOR="70", ZONE_POSITION="1")
    add(s, 31, "JAIL_328", ZONE_POSITION="2")
    right = add(s, 32, "CATA_479t2", CREATOR="70", ZONE_POSITION="3")
    assert "同源" in p.choose(s).reason and p.last_candidates[0].source == 31
    right.tags["CREATOR"] = "71"
    assert "同源" not in p.choose(s).reason
    assert "只召唤" in p._play_value(left, s)[1] and p._play_value(right, s)[0] < 0


def test_maul_last_charge_and_delayed_bulwark(cards):
    s, p = position("HERO_04", mana=6), Policy(cards)
    p.bind_deck(s, DATA_VERSION, PURE_PALADIN.code)
    add(s, 30, "CATA_472", zone="PLAY", legal=False, HEALTH="2", DAMAGE="1")
    s.entity(10).tags["ATK"] = "2"
    s.options.append(Option(1, "POWER", 10, targets=[20], has_targets=True))
    wall = add(s, 32, "CATA_475")
    add(s, 47, "CATA_480", zone="SECRET", legal=False)
    assert p.choose(s).source == 32 and "最后一次攻击" in p.last_candidates[0].reason
    assert p.damage(wall, s) == 0 and "分2次" in p._play_value(wall, s)[1]
    s.entity(20).tags["HEALTH"] = "2"
    assert p.choose(s).kind == "attack" and p.last_candidates[0].score >= 1000


def test_paladin_draft_counts_neutrals_and_auras(cards):
    draft = DraftAdvisor(cards)
    pure = ["CORE_ICC_038", "JAIL_328"] * 9
    mixed = pure + ["YOP_031"]
    assert draft.rank(["JAIL_035"], pure, "PALADIN")[0].score > draft.rank(["JAIL_035"], mixed, "PALADIN")[0].score
    assert draft.profile(["TIME_019"])["aoe"] == 0
    assert draft.profile(["TIME_019", "END_011"])["aoe"] == 1
    reasons = draft.rank(["YOP_031"], pure, "PALADIN")[0].reasons
    assert any("首张中立" in why for why in reasons)


def test_format_filter_and_queue_association(tmp_path):
    d = tmp_path / "Logs/Hearthstone_2026_11_22_14_33_52"
    d.mkdir(parents=True)
    records = []
    for tm, event, deck, name, ident in (
            ("14:00:00.0", "Finished Editing Deck:", CTA_PALADIN, "骑士", 1),
            ("14:01:00.0", "Finding Game With Deck:", PURE_PALADIN, "骑士", 2),
            ("14:06:00.0", "Finding Game With Deck:", CTA_PALADIN, "骑士", 1)):
        records.extend(f"I {tm} {message}" for message in (event, f"### {name}", f"# Deck ID: {ident}", deck.code))
    (d / "Decks.log").write_text("\n".join(records), encoding="utf8")
    available = decks(str(tmp_path))
    assert [x["code"] for x in decks_for_mode(available, "standard")] == [PURE_PALADIN.code]
    assert [x["code"] for x in decks_for_mode(available, "wild")] == [CTA_PALADIN.code]
    s = position("HERO_04")
    s.create_clock = "14:01:25.0"
    assert queued_deck_code(d, s) == PURE_PALADIN.code
    s.previous_create_clock, s.create_clock = s.create_clock, "14:03:25.0"
    assert queued_deck_code(d, s) == ""
    s.create_clock = "14:06:15.0"
    assert queued_deck_code(d, s) == CTA_PALADIN.code
    s.game_type = "GT_ARENA"
    assert queued_deck_code(d, s) == ""


@pytest.mark.parametrize("guide", STANDARD_GUIDES, ids=lambda g: g.key)
def test_reference_deck_roundtrips_with_real_card_rules(cards, guide):
    decoded = decode_deck(guide.code)
    ids = {c["id"] for c in cards.deck(guide.code)}
    assert decoded["format"] == 2 and sum(n for _, n in decoded["cards"]) == 30
    assert identify_deck(cards, guide.code, guide.hero, DATA_VERSION) == guide
    assert set(guide.openers.split() + guide.signatures.split()) <= ids
    for payoff, supports in PAIRED_KEEPS.get(guide.key, {}).items():
        assert {payoff, *supports} <= ids


@pytest.mark.parametrize("version", [None, 37002, 37004, 37200])
def test_other_patch_or_hero_never_activates_standard_guide(cards, version):
    guide = STANDARD_GUIDES[0]
    assert identify_deck(cards, guide.code, guide.hero, version) is None
    assert identify_deck(cards, guide.code, "MAGE", DATA_VERSION) is None
    assert identify_deck(cards, "AA==", guide.hero, DATA_VERSION) is None


def test_all_classes_and_same_class_archetypes(cards):
    assert {g.hero for g in STANDARD_GUIDES} == set(CLASS_NAMES)
    p, s = Policy(cards), position()
    def decision(key):
        p.bind_deck(s, DATA_VERSION, GUIDES[key].code)
        return p.choose(s)
    add(s, 30, "CORE_CS2_172", zone="PLAY", targets=[20, 41], CARDTYPE="MINION", ATK="3", HEALTH="5")
    add(s, 41, "CORE_CS2_172", zone="PLAY", owner=2, legal=False, CARDTYPE="MINION", ATK="2", HEALTH="2")
    assert decision("yogg-hybrid-warrior").target == 20
    assert decision("yogg-control-warrior-3").target == 41


def test_prewritten_cache_and_wild_format_disable_standard_guides(cards, monkeypatch):
    guide = STANDARD_GUIDES[0]
    s, p = position(), Policy(cards)
    s.game_type, s.format_type = "GT_CASUAL", "FT_WILD"
    p.bind_deck(s, DATA_VERSION, guide.code)
    assert p.guide is None
    monkeypatch.setitem(cards.by_id, "BE_553", {**cards.get("BE_553"), "cost": 2})
    assert identify_deck(cards, guide.code, guide.hero, DATA_VERSION) is None


def test_quest_and_coin_keep_only_the_eligible_entities(cards):
    s, p = position("HERO_09"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, GUIDES["sentence-quest-priest"].code)
    for eid, cid in ((30, "TLC_817"), (31, "BE_220"), (32, "BE_220"), (33, "GAME_005")):
        add(s, eid, cid)
    add(s, 34, "BE_220", owner=2)
    choice = Choice(2, "me", "MULLIGAN", entities=[30, 31, 32, 33, 34])
    assert p.mulligan(s, choice) == [32]
    assert p.choose(s).source == 30
    s.game_type = "GT_ARENA"
    p.bind_deck(s, DATA_VERSION, GUIDES["sentence-quest-priest"].code)
    assert p.guide is None and 30 in p.mulligan(s, choice)


def test_buff_needs_an_opening_body(cards):
    s, p = position("HERO_07"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, GUIDES["vault-zoo-warlock"].code)
    for eid, cid in ((30, "BE_094"), (31, "BE_728"), (32, "TIME_029")):
        add(s, eid, cid)
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 31, 32])
    assert 30 in p.mulligan(s, choice)
    add(s, 33, "TLC_603")
    choice.entities.append(33)
    assert p.mulligan(s, choice) == [31, 32]


def test_public_matchup_evidence_ignores_generated_private_and_ambiguous_cards(cards):
    s, p = position(), Policy(cards)
    p.bind_deck(s, DATA_VERSION)
    add(s, 43, "TIME_750", zone="GRAVEYARD", owner=2, legal=False)
    card = add(s, 44, "CORE_EX1_606", zone="HAND", owner=2, legal=False)
    s.played_card_ids[2] = {"TIME_750", "CORE_EX1_606"}
    assert p._read_opponent(s) is None
    card.tags.update(ZONE="GRAVEYARD", CREATOR="53")
    assert p._read_opponent(s) is None
    card.tags.pop("CREATOR")
    assert p._read_opponent(s).key == "yogg-control-warrior-3"
    assert observed_opponent("WARRIOR", s.played_card_ids[2] | {"CAP_105", "CAP_107"}) is None


def test_real_paladin_draft_preserves_both_highlander_payoffs(cards):
    # session-20261116-011750, 01:19:22. Only picks confirmed BEFORE the offer.
    deck = ("WW_337 CORE_LOE_011 WW_351 WW_336 TTN_812 TTN_906 CS3_038 WORK_003 TIME_018 "
            "BE_153 END_013 TIME_019 CORE_GVG_061 CORE_CFM_753 BE_152 VAC_934").split()
    advisor = DraftAdvisor(cards)
    ranked = advisor.rank(["BE_153", "TIME_428", "END_012"], deck, "PALADIN")
    assert ranked[0].card_ids == ["TIME_428"]
    duplicate = next(r for r in ranked if r.index == 0)
    assert duplicate.components["constraints"] == -24
    assert advisor.rank(["BE_153"], deck + ["BE_153"], "PALADIN")[0].components["constraints"] == 0


def test_arena_uses_actual_deck_and_class_for_curve(cards):
    a = DraftAdvisor(cards)
    fast = ["CAP_107"] * 10 + ["FIR_929"] * 10
    slow = ["CORE_CS2_029"] * 10 + ["BE_550"] * 10
    assert arena_plan("MAGE", a.profile(fast)).style == "tempo"
    assert arena_plan("MAGE", a.profile(slow)).style == "control"
    assert not a.features(cards.get("BE_085")).early
    assert not a.features(cards.get("BE_550")).removal
    assert a.rank(["FIR_929"], slow, "HUNTER")[0].components["curve"] >= a.rank(["FIR_929"], slow, "MAGE")[0].components["curve"]
    s, p = position("HERO_08"), Policy(cards)
    s.game_type = "GT_ARENA"
    p.bind_deck(s, DATA_VERSION, arena_deck=slow, arena_class="MAGE")
    assert p.style == "control"
    p.bind_deck(s, DATA_VERSION, arena_deck=slow, arena_class="HUNTER")
    assert p.style == "midrange"


def test_face_damage_combines_only_distinct_affordable_legal_sources(cards):
    s, p = position("HERO_05", mana=6), Policy(cards)
    s.entities[20].tags.update(HEALTH="6", ARMOR="2")
    add(s, 30, "CORE_CS2_029", targets=[20])
    add(s, 31, "HERO_05bp", zone="PLAY")
    # An expensive legal body competes for the same mana.
    add(s, 32, "BE_550")
    action = p.choose(s)
    assert action.source == 31 and "组合斩杀" in action.reason
    s.entity(2).tags["RESOURCES"] = "5"
    assert "组合斩杀" not in p.choose(s).reason
    s.entity(2).tags["RESOURCES"] = "6"
    add(s, 40, "", zone="SECRET", owner=2, legal=False)
    assert "组合斩杀" not in p.choose(s).reason
    s.entities.pop(40)
    s.options = [s.options[0], s.options[1], Option(3, "POWER", 30, targets=[20], has_targets=True)]
    assert "组合斩杀" not in p.choose(s).reason


def test_control_holds_removal_and_equality_needs_followup(cards):
    s, p = position("HERO_04"), Policy(cards)
    p.bind_deck(s, DATA_VERSION, GUIDES["amitut-holy-paladin-2"].code)
    add(s, 30, "CORE_CS2_029", targets=[20])
    assert p.choose(s).kind == "end_turn"
    for eid in (41, 42):
        add(s, eid, "CORE_CS2_172", zone="PLAY", owner=2, legal=False, CARDTYPE="MINION", HEALTH="8", ATK="6")
    s.options[1].targets.append(41)
    add(s, 31, "CORE_EX1_619")
    add(s, 32, "CORE_CS2_093")
    assert p.choose(s).source == 31
    s.entity(2).tags["RESOURCES"] = "4"
    assert p.choose(s).source != 31


def test_hunter_plays_mummy_before_discarding_it_to_time_claw(cards):
    # Hunter game, turn 12, options 49 from the November 16 Power.log.
    s, p = position("HERO_05", mana=2), Policy(cards)
    s.game_type = "GT_ARENA"
    s.entity(10).tags.update(ATK="4", HEALTH="24")
    s.options.append(Option(1, "POWER", 10, targets=[20], has_targets=True))
    add(s, 45, "END_016", zone="PLAY", legal=False, CARDTYPE="WEAPON", DURABILITY="2", ATK="4")
    add(s, 71, "CORE_ULD_723")
    add(s, 107, "WW_331t", legal=False)
    p.bind_deck(s, DATA_VERSION)
    p.style = "tempo"
    action = p.choose(s)
    assert (action.kind, action.source) == ("play", 71) and "时空之爪" in action.reason
    s.entity(20).tags["HEALTH"] = "4"
    assert p.choose(s).kind == "attack"


def test_mulligan_preserves_unknown_slots_and_excludes_all_coin_variants(cards):
    s, p = position(), Policy(cards)
    for eid, cid in ((30, ""), (31, "BE_009"), (32, "GAME_005"), (33, "SCENE_123")):
        add(s, eid, cid)
    s.entity(33).tags["COIN_CARD"] = "1"
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 31, 32, 33])
    assert [e.id for e in s.mulligan_slots(choice)] == [30, 31]
    assert p.mulligan(s, choice) == [31]


def test_location_deployment_and_activation_are_separate_legal_actions(cards):
    s, p = position(), Policy(cards)
    location = add(s, 30, "BE_561")
    assert p.choose(s).kind == "play"
    location.tags["ZONE"] = "PLAY"
    s.entity(10).tags["ARMOR"] = "3"
    action = p.choose(s)
    assert action.kind == "location" and "6/6" in action.reason
    clicks = []
    e = Engine(Config())
    e.layout = SimpleNamespace(entity=lambda state, eid: eid)
    e.driver = SimpleNamespace(click=clicks.append, move=lambda *_: None)
    assert e.execute(s, action) and clicks == [30]
    s.options[1].error = "EXHAUSTED"
    assert p.choose(s).kind == "end_turn"
    with pytest.raises(RuntimeError, match="合法选项"):
        e.execute(s, action)
    assert clicks == [30]


@pytest.mark.parametrize("day,valid", [(date(2026, 11, 16), False), (date(2026, 11, 21), True),
                                       (date(2026, 11, 29), False), (None, False)])
def test_shared_client_data_marker_needs_a_contemporary_date(day, valid):
    assert snapshot_applies(37003, day) == valid


@pytest.mark.parametrize("folder,played_on,expected", [
    ("Hearthstone_2026_11_07_09_00_01", None, None),
    ("Hearthstone_2026_11_21_09_00_01", None, 37003),
    ("copied-replay", None, None),
    ("copied-replay", date(2026, 11, 21), 37003),
])
def test_replay_uses_the_date_of_the_game(tmp_path, cards, folder, played_on, expected):
    session = tmp_path / folder
    session.mkdir()
    (session / "Hearthstone.log").write_text("*** BattleNet version: Product = 37.0.0.0, Data = 37003")
    power = session / "Power.log"
    power.write_text("D 12:00:00 GameState.DebugPrintPower() - CREATE_GAME\n"
                     "D 12:00:01 GameState.DebugPrintOptions() - id=5\n")
    policy = Policy(cards)
    result = replay(power, policy, played_on=played_on)
    assert result["option_packets"] == 1 and result["games"][0]["data_version"] == 37003
    assert policy.data_version == expected


def test_session_version_and_deck_do_not_leak_across_games(tmp_path, cards, monkeypatch):
    class ReviewedDay(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 11, 21, 12)
    monkeypatch.setattr("lushi.engine.datetime", ReviewedDay)
    assert client_data_version(tmp_path) is None
    (tmp_path / "Hearthstone.log").write_text("*** BattleNet version: Product = 37.0.0.0, Data = 37003")
    e, s = Engine(Config()), position()
    e.follower.path = tmp_path / "Power.log"
    e.policy = Policy(cards)
    e.queued_deck = (e.follower.generation, STANDARD_GUIDES[0].code)
    e.sync_strategy(s)
    assert e.policy.guide == STANDARD_GUIDES[0]
    s.game_number += 1
    e.sync_strategy(s)
    assert e.policy.guide is None
    e.queued_deck = (e.follower.generation, STANDARD_GUIDES[0].code)
    e.follower.generation += 1
    e.sync_strategy(s)
    assert e.policy.guide is None


def test_results_separate_patch_mode_and_incomplete_games():
    row = dict(policy_revision="x", data_version=37003, mode="arena", deck="A", result="WON", joined_in_progress=False)
    result = summarize([row, {**row, "result": "LOST"}, {**row, "joined_in_progress": True},
                        {**row, "result": "TIED"}, {**row, "mode": "standard"}, {**row, "data_version": 37004}])
    assert len(result["groups"]) == 3 and sum(result["excluded"].values()) == 2
    group = result["groups"][0]
    assert group["games"] == 2 and group["win_rate"] == .5 and group["wilson_95"] == [.0945, .9055]
