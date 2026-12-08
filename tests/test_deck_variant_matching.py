from base64 import b64encode
from collections import Counter
from dataclasses import replace

import pytest

from lushi.cards import Cards, decode_deck
from lushi import strategy_library as strategy
from lushi.strategy_library import (CTA_PALADIN, DATA_VERSION, LADDER_GUIDES, LOCAL_GUIDES, PURE_PALADIN,
                                    STANDARD_GUIDES, WILD_GUIDES, match_deck, unmet_core, validated_deck,
                                    verified_cores)


def encode_deck(deck: dict) -> str:
    """Encode the main deck and owner-bound sideboard entries, including custom counts."""
    raw = bytearray()

    def write(*numbers):
        for n in numbers:
            while n >= 128:
                raw.append((n & 127) | 128)
                n >>= 7
            raw.append(n)

    def cards_by_count(entries):
        for count in (1, 2, None):
            group = [row for row in entries if (row[1] > 2 if count is None else row[1] == count)]
            write(len(group))
            for dbf, qty, *owner in sorted(group):
                write(dbf)
                if count is None:
                    write(qty)
                write(*owner)

    write(0, 1, deck["format"], len(deck["heroes"]), *deck["heroes"])
    cards_by_count(deck["cards"])
    write(int(bool(deck["sideboards"])))
    if deck["sideboards"]:
        cards_by_count(deck["sideboards"])
    return b64encode(raw).decode()


def edit_deck(cards, code, swaps=(), *, sides=None) -> str:
    """Replace one actual copy per pair, optionally replacing the raw sideboard list."""
    deck = decode_deck(code)
    counts = Counter(dict(deck["cards"]))
    for removed, added in swaps:
        old, new = (cards.get(cid)["dbfId"] for cid in (removed, added))
        assert counts[old] > 0
        counts[old] -= 1
        counts[new] += 1
    deck["cards"] = [(dbf, n) for dbf, n in counts.items() if n]
    if sides is not None:
        deck["sideboards"] = sides
    return encode_deck(deck)


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def mutate(cards, guide, cut):
    """Replace all copies in a group with distinct, cheap, class-compatible cards."""
    deck = decode_deck(guide.code)
    forbidden = set(cut.split())
    present = {cards.by_dbf[i]["id"] for i, _ in deck["cards"]}
    removed = [cards.by_dbf[i]["id"] for i, n in deck["cards"] for _ in range(n)
               if cards.by_dbf[i]["id"] in forbidden]
    assert removed, (guide.key, cut)
    fillers = (c["id"] for c in cards.by_id.values()
               if c.get("collectible") and c.get("cardClass") == guide.hero and c.get("cost", 99) <= 3
               and c.get("type") == ("SPELL" if guide.family == "oldy-mug-shaman" else "MINION")
               and c["id"] not in present | forbidden and not c["id"].startswith(("VAN_", "HERO_")))
    sides = [row for row in deck["sideboards"] if cards.by_dbf[row[2]]["id"] not in removed]
    return edit_deck(cards, guide.code, [(cid, next(fillers)) for cid in removed], sides=sides)


# Independent invalidation examples for every local and researched family.
CORE_CUTS = {
    "blood-dk": "BE_285 BE_287 BE_283", "void-cthun-dh": "BE_013", "chef-druid": "JAIL_860",
    "yogg-merithra-druid": "CATA_140", "nzoth-mech-hunter": "BE_017", "burn-mage": "CATA_458",
    "holy-paladin": "BE_143 BE_146", "pure-paladin": "JAIL_327 JAIL_516", "quest-priest": "TLC_817",
    "ayaya-rogue": "JAIL_504", "oldy-mug-shaman": "JAIL_800", "zee-shaman": "JAIL_800",
    "cthun-herald-zee-shaman": "BE_013", "vault-zoo-warlock": "BE_085 BE_728", "harold-warlock": "CATA_190h",
    "yogg-warrior": "BE_009", "yogg-control-warrior-3": "BE_009", "rainbow-dk": "JAIL_443 TTN_850",
    "token-dh": "SW_039", "miracle-druid": "JAIL_718", "highlander-hunter": "LOE_011 WW_815 ULD_003",
    "exodia-mage": "TLC_460", "cta-paladin": "LOOT_093", "shadow-priest": "SW_448",
    "nzoth-rogue": "BE_017", "shudder-shaman": "GIL_820", "boarlock": "SW_075",
    "pirate-warrior": "CAP_103 CAP_106 CAP_107", "broxigar": "TIME_020", "menagerie-quest": "TLC_229",
    "coin-rogue": "JAIL_407",
    "renathal-uub-reno-death-knight-280-legend-unknown-score-13-3": "TTN_850",
    "renathal-reno-druid-58-legend-unknown-score-16-10": "LOE_011 WW_0700 ULD_003",
    "renathal-secret-mage-21-legend-unknown-score-8-5": "REV_515 REV_841 UNG_113",
    "lynessa-libram-paladin-38-legend-unknown-score-11-3": "VAC_507",
    "big-quest-priest-143-legend-unknown-score-11-9": "TLC_817",
    "miracle-rogue-238-legend-zeddyhs-score-19-3": "KAR_711 BE_721",
    "renathal-reno-warlock-1-legend-majortomhs-score-42-13": "LOE_011 WW_0700 ULD_003",
    "igneous-warrior-383-legend-aloemoo-score-15-10": "TID_714",
}


def fmt_for(guide):
    return "FT_STANDARD" if decode_deck(guide.code)["format"] == 2 else "FT_WILD"


@pytest.mark.parametrize("guide", STANDARD_GUIDES + WILD_GUIDES + LOCAL_GUIDES + LADDER_GUIDES
                         + (PURE_PALADIN, CTA_PALADIN), ids=lambda g: g.key)
def test_every_exact_reference_exhibits_an_engine_and_loses_it_when_cut(cards, guide):
    fmt = fmt_for(guide)
    field = guide.study is not None
    match = match_deck(cards, guide.code, guide.hero, DATA_VERSION, fmt, field=field)
    assert match.guide == guide and match.exact and match.core_cards and match.overlap == match.total
    assert match.missing == match.added == () and not match.sideboard_changed
    code = mutate(cards, guide, CORE_CUTS[guide.family])
    actual = validated_deck(cards, code, guide.hero, fmt)
    assert actual
    assert not any(g.family == guide.family for g, _ in verified_cores(cards, actual, guide.hero, fmt, field=field))
    match = match_deck(cards, code, guide.hero, DATA_VERSION, fmt, field=field)
    assert match is None or match.guide.family != guide.family


FLEX_CUT = {
    "blood-dk": "BE_285", "void-cthun-dh": "BE_771", "chef-druid": "JAIL_507",
    "nzoth-mech-hunter": "BE_550", "burn-mage": "CATA_452", "holy-paladin": "BE_183",
    "quest-priest": "JAIL_912", "ayaya-rogue": "JAIL_503", "zee-shaman": "JAIL_850",
    "harold-warlock": "JAIL_511", "yogg-warrior": "BE_561", "pure-paladin": "JAIL_397",
    "rainbow-dk": "TOY_823", "token-dh": "CATA_526", "miracle-druid": "TID_001",
    "highlander-hunter": "WON_025", "exodia-mage": "ETC_206", "cta-paladin": "YOP_031",
    "shadow-priest": "SW_446", "nzoth-rogue": "SW_405", "shudder-shaman": "SW_115",
    "boarlock": "LOOT_017", "pirate-warrior": "DRG_056",
}


@pytest.mark.parametrize("guide", LADDER_GUIDES, ids=lambda g: g.family)
def test_each_ladder_guide_tolerates_a_fully_missing_support_signature(cards, guide):
    cut = FLEX_CUT[guide.family]
    code = mutate(cards, guide, cut)
    result = match_deck(cards, code, guide.hero, DATA_VERSION, fmt_for(guide), field=True)
    assert result and result.guide.family == guide.family and not result.main_exact
    removed = sum(n for i, n in decode_deck(guide.code)["cards"] if cards.by_dbf[i]["id"] == cut)
    assert result.overlap == result.total - removed
    assert unmet_core(cards, code, guide.hero, DATA_VERSION, fmt_for(guide), field=True) == ""


def test_single_core_copy_suffices_and_differences_use_actual_copy_counts(cards):
    code = edit_deck(cards, CTA_PALADIN.code, [("LOOT_093", "EX1_130")])
    result = match_deck(cards, code, "PALADIN", DATA_VERSION, "FT_WILD", field=True)
    assert result.guide is CTA_PALADIN and result.core_cards == ("LOOT_093",)
    assert result.missing == (("LOOT_093", 1),) and result.added == (("EX1_130", 1),)
    assert (result.overlap, result.total, result.main_exact, result.sideboard_exact) == (29, 30, False, True)
    code = edit_deck(cards, code, [("LOOT_093", "EX1_130")])
    assert match_deck(cards, code, "PALADIN", DATA_VERSION, "FT_WILD", field=True) is None
    assert "28/30" in unmet_core(cards, code, "PALADIN", DATA_VERSION, "FT_WILD", field=True)
    assert "战斗号角" in unmet_core(cards, code, "PALADIN", DATA_VERSION, "FT_WILD", field=True)


def test_same_rules_reprints_share_overlap_and_different_rules_retain_their_identity(cards):
    code = edit_deck(cards, CTA_PALADIN.code,
                     [("CORE_ICC_038", "ICC_038"), ("LEG_TTN_908", "TTN_908")])
    result = match_deck(cards, code, "PALADIN", DATA_VERSION, "FT_WILD", field=True)
    assert result.exact and result.overlap == 30 and not result.missing and not result.added
    assert cards.get("CORE_ICC_910")["name"] == cards.get("ICC_910")["name"]
    assert cards.get("CORE_ICC_910")["cost"] != cards.get("ICC_910")["cost"]
    assert not cards.same_printing("CORE_ICC_910", "ICC_910")


def test_pure_uses_only_actual_recruit_and_real_no_commander_variant(cards):
    owner = cards.get("JAIL_397")["dbfId"]
    troop = cards.get("TLC_438")["dbfId"]
    alternate = edit_deck(cards, PURE_PALADIN.code, sides=[(troop, 1, owner)])
    result = match_deck(cards, alternate, "PALADIN", DATA_VERSION)
    assert result.main_exact and not result.exact and result.sideboard_changed
    assert "JAIL_035" in result.core_cards and "JAIL_328" not in result.core_cards
    swaps = [("JAIL_035", "CORE_EX1_362")] * 2
    assert match_deck(cards, edit_deck(cards, alternate, swaps), "PALADIN", DATA_VERSION) is None
    chosen_payoff = match_deck(cards, edit_deck(cards, PURE_PALADIN.code, swaps), "PALADIN", DATA_VERSION)
    assert chosen_payoff and "JAIL_328" in chosen_payoff.core_cards and "JAIL_035" not in chosen_payoff.core_cards
    no_commander = edit_deck(cards, PURE_PALADIN.code, [("JAIL_397", "CORE_EX1_362")], sides=[])
    result = match_deck(cards, no_commander, "PALADIN", DATA_VERSION)
    assert result.overlap == 29 and result.sideboard_changed and "JAIL_328" not in result.core_cards
    assert validated_deck(cards, edit_deck(cards, no_commander, sides=[(troop, 1, owner)]),
                          "PALADIN", "FT_STANDARD") is None
    assert validated_deck(cards, edit_deck(cards, PURE_PALADIN.code, sides=[]), "PALADIN", "FT_STANDARD") is None


@pytest.mark.parametrize("family,cut,add,word", [
    ("chef-druid", "JAIL_EVENT_100", "CORE_CS2_182", "3 费"),
    ("oldy-mug-shaman", "JAIL_805", "CS2_172", "穆格"),
    ("zee-shaman", "JAIL_850", "EX1_259", "兹伊"),
    ("shadow-priest", "SW_446", "CORE_CS2_004", "暗影"),
    ("highlander-hunter", "WON_025", "WW_331", "重复"),
])
def test_start_of_game_restrictions_are_checked_with_intact_signatures(cards, family, cut, add, word):
    guide = next(g for g in LADDER_GUIDES + STANDARD_GUIDES if g.family == family)
    code = edit_deck(cards, guide.code, [(cut, add)])
    fmt = fmt_for(guide)
    assert validated_deck(cards, code, guide.hero, fmt)
    assert match_deck(cards, code, guide.hero, DATA_VERSION, fmt, field=True) is None
    assert word in unmet_core(cards, code, guide.hero, DATA_VERSION, fmt, field=True)


def test_full_reference_never_crosses_format_size_or_version(cards):
    assert validated_deck(cards, edit_deck(cards, CTA_PALADIN.code, [("EX1_136", "REV_018")]),
                          "PALADIN", "FT_WILD") is None
    highlander = next(g for g in LADDER_GUIDES if g.family == "highlander-hunter")
    broken = edit_deck(cards, highlander.code, [("REV_018", "EX1_609")])
    assert validated_deck(cards, broken, "HUNTER", "FT_WILD") is None
    assert validated_deck(cards, CTA_PALADIN.code, "MAGE", "FT_WILD") is None
    assert validated_deck(cards, CTA_PALADIN.code, "PALADIN", "FT_STANDARD") is None
    assert match_deck(cards, CTA_PALADIN.code, "PALADIN", DATA_VERSION + 1, "FT_WILD", field=True) is None
    assert not unmet_core(cards, CTA_PALADIN.code, "PALADIN", DATA_VERSION + 1, "FT_WILD", field=True)


def test_boar_needs_a_working_revival_or_copy_package(cards):
    guide = next(g for g in LADDER_GUIDES if g.family == "boarlock")
    no_sheep = mutate(cards, guide, "GVG_076")
    assert match_deck(cards, no_sheep, guide.hero, DATA_VERSION, "FT_WILD", field=True) is None
    assert "自爆绵羊" in unmet_core(cards, no_sheep, guide.hero, DATA_VERSION, "FT_WILD", field=True)
    broken = mutate(cards, guide, "UNG_830 BE_017")
    assert match_deck(cards, broken, guide.hero, DATA_VERSION, "FT_WILD", field=True) is None
    one_mask = edit_deck(cards, broken, [("LOOT_017", "DINO_402")])
    assert match_deck(cards, one_mask, guide.hero, DATA_VERSION, "FT_WILD", field=True) is None
    two_masks = edit_deck(cards, one_mask, [("LOOT_017", "DINO_402")])
    result = match_deck(cards, two_masks, guide.hero, DATA_VERSION, "FT_WILD", field=True)
    assert result and {"DINO_402", "SW_075"} <= set(result.core_cards)
    assert not {"BE_017", "UNG_830"}.intersection(result.core_cards)


def test_equal_evidence_from_same_family_retains_plan_and_cross_family_ties_fall_back(cards, monkeypatch):
    quest = next(g for g in LADDER_GUIDES if g.family == "quest-priest")
    code = edit_deck(cards, quest.code, [("BE_017", "CS2_172")])
    result = match_deck(cards, code, "PRIEST", DATA_VERSION, field=True)
    assert result.guide == quest and result.overlap == 29 and not result.exact
    alternative = replace(CTA_PALADIN, key="another-plan")
    monkeypatch.setitem(strategy._ENGINES, alternative.key, ("LOOT_093",))
    monkeypatch.setattr(strategy, "guides_for", lambda *args, **kwargs: (CTA_PALADIN, alternative))
    assert match_deck(cards, CTA_PALADIN.code, "PALADIN", DATA_VERSION, "FT_WILD") is None
    assert not unmet_core(cards, CTA_PALADIN.code, "PALADIN", DATA_VERSION, "FT_WILD")


def test_real_twenty_card_priest_validates_only_with_azalina_and_no_conflicting_deck_size(cards):
    code = "AAEBAdG+BQiH9wPwnwShtgS43ATF5AT9xAXX0gbn2AcG9/wCorYE8tsE7fcFzsAGna0HAAEC6e0G/cQFwIQH/cQFAAA="
    actual = validated_deck(cards, code, "PRIEST", "FT_WILD")
    assert sum(n for _, n in actual["cards"]) == 20
    assert match_deck(cards, code, "PRIEST", DATA_VERSION, "FT_WILD", field=True) is None
    assert not unmet_core(cards, code, "PRIEST", DATA_VERSION, "FT_WILD", field=True)
    assert validated_deck(cards, code, "MAGE", "FT_WILD") is None
    assert validated_deck(cards, edit_deck(cards, code, [("JAIL_430", "CORE_CS2_004")]), "PRIEST", "FT_WILD") is None
    assert validated_deck(cards, edit_deck(cards, code, [("REV_011", "REV_018")]), "PRIEST", "FT_WILD") is None
    guide = next(g for g in LADDER_GUIDES if g.family == "shadow-priest")
    assert validated_deck(cards, edit_deck(cards, guide.code, [("WW_394", "JAIL_430")]), "PRIEST", "FT_WILD") is None


def test_real_low_overlap_nzoth_rogue_identifies_exactly_the_hand_summon_package(cards):
    code = "AAEBAcrJBgTw5gLj0wSI2QeF6wcN9bsC3+MCx84D590D/u4D/+4DvYAEkZ8E958Et7ME9d0EracGwZcHAAA="
    actual = validated_deck(cards, code, "ROGUE", "FT_WILD")
    routes = {g.family: set(core) for g, core in verified_cores(cards, actual, "ROGUE", "FT_WILD", field=True)}
    assert routes["nzoth-rogue"] == {"BE_017", "LOOT_412", "TID_078"}
    assert match_deck(cards, code, "ROGUE", DATA_VERSION, "FT_WILD", field=True) is None
    assert not unmet_core(cards, code, "ROGUE", DATA_VERSION, "FT_WILD", field=True)
    for key in ("LOOT_412", "TID_078"):
        other = validated_deck(cards, edit_deck(cards, code, [(key, "CS2_172")]), "ROGUE", "FT_WILD")
        assert "nzoth-rogue" not in {g.family for g, _ in verified_cores(cards, other, "ROGUE", "FT_WILD", field=True)}


def test_a_quest_in_etc_cannot_run_the_main_deck_engine(cards):
    guide = next(g for g in LADDER_GUIDES if g.family == "exodia-mage")
    sides = decode_deck(guide.code)["sideboards"]
    quest = cards.get("TLC_460")["dbfId"]
    banked = [(quest, 1, sides[0][2]), *sides[1:]]
    code = edit_deck(cards, guide.code, [("TLC_460", "CS2_172")], sides=banked)
    actual = validated_deck(cards, code, "MAGE", "FT_WILD")
    assert actual and not any(g.family == "exodia-mage" for g, _ in verified_cores(cards, actual, "MAGE", "FT_WILD", field=True))
    result, why = strategy.review_deck(cards, code, "MAGE", DATA_VERSION, "FT_WILD", field=True)
    assert result is None and "39/40" in why and "禁忌序列" in why


def test_a_lone_call_to_arms_with_no_recruits_cannot_enable_even_the_engine_only(cards):
    guide = CTA_PALADIN
    deck = decode_deck(guide.code)
    cheap_minions = [(i, n) for i, n in deck["cards"]
                     if cards.by_dbf[i]["type"] == "MINION" and cards.by_dbf[i]["cost"] <= 2]
    main_ids = set(dict(deck["cards"]))
    spells = (c["id"] for c in cards.by_id.values() if c.get("collectible") and c["type"] == "SPELL"
              and c.get("cardClass") == "PALADIN" and c["dbfId"] not in main_ids)
    swaps = [(cards.by_dbf[i]["id"], next(spells)) for i, n in cheap_minions for _ in range(n)]
    code = edit_deck(cards, guide.code, swaps)
    actual = validated_deck(cards, code, "PALADIN", "FT_WILD")
    assert actual and not any(g.family == "cta-paladin" for g, _ in verified_cores(cards, actual, "PALADIN", "FT_WILD", field=True))
