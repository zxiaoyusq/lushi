"""Recognise a playable engine in a constructed list far from a reference deck."""
from dataclasses import dataclass

from .strategy_library import DATA_VERSION, current_card_rules, review_deck, validated_deck, verified_cores


@dataclass(frozen=True)
class CorePlan:
    family: str
    name: str
    style: str
    core_cards: tuple[str, ...]


def assess_deck(cards, code, hero, version, fmt, *, field=False):
    """Use the same actual list and reference decision in the policy and the library UI."""
    actual = validated_deck(cards, code, hero, fmt)
    if not actual or version != DATA_VERSION or not current_card_rules(cards):
        return actual, None, None, ""
    match, reason = review_deck(cards, code, hero, version, fmt, field=field)
    independent = None if match else core_plan(cards, actual, hero, fmt, field=field)
    return actual, match, independent, reason


def core_plan(cards, decoded, hero, fmt, *, field=False):
    candidates = verified_cores(cards, decoded, hero, fmt, field=field)
    rows = [(cards.by_dbf[dbf], n) for dbf, n in decoded["cards"]]
    actual = {cards.printing_key(c["id"]) for c, _ in rows}

    def quantity(predicate):
        return sum(n for c, n in rows if predicate(c))

    def school_count(school):
        return quantity(lambda c: c.get("type") == "SPELL" and c.get("spellSchool") == school)

    def supported(guide, core):
        family = guide.family
        if family == "cta-paladin":
            return quantity(lambda c: c.get("type") == "MINION" and c.get("cost", 99) <= 2) >= 6
        if family == "pure-paladin":
            has_troop = any(cards.by_dbf[owner]["id"] == "JAIL_397" for _, _, owner in decoded["sideboards"])
            return has_troop or quantity(lambda c: c.get("type") == "MINION" and c.get("cost") == 2) >= 4
        if family == "holy-paladin":
            return school_count("HOLY") >= 6
        if family == "quest-priest":
            return school_count("HOLY") >= 6 and school_count("SHADOW") >= 6
        if family == "shadow-priest":
            return school_count("SHADOW") >= 4 and quantity(
                lambda c: c.get("type") == "MINION" and c.get("cost", 99) <= 2 and c.get("attack", 0) > 0) >= 6
        if family == "chef-druid":
            # The verified opening condition itself changes how mana should be spent.
            return True
        if family == "boarlock":
            return len(core) >= 2  # Boar plus a verified copy or resummon package.
        if family == "nzoth-rogue" and {"BE_017", "TID_078", "LOOT_412"} <= set(core):
            # This line pulls N'Zoth from hand. Extra minions dilute that pull.
            return quantity(lambda c: c.get("type") == "MINION") <= 5
        if family in ("nzoth-mech-hunter", "nzoth-rogue") and quantity(
                lambda c: c.get("type") == "MINION" and "DEATHRATTLE" in c.get("mechanics", ())) < 4:
            return False
        keys = {cards.printing_key(cid) for cid in core}
        signals = {cards.printing_key(cid) for cid in guide.signatures.split()} & actual
        # A generic single legendary, a common opener or a similarity score alone
        # cannot establish an archetype. Require several actual pieces of evidence.
        return len(keys) >= 2 and bool(signals) and len(keys | signals) >= 3

    families = {}
    for guide, core in candidates:
        if supported(guide, core) and guide.family not in families:
            families[guide.family] = CorePlan(guide.family, guide.name, guide.style, core)
    if field and fmt == "FT_WILD":
        local = _local_wild_core(rows, actual, hero, cards)
        if local:
            families[local.family] = local
    return next(iter(families.values())) if len(families) == 1 else None


def _local_wild_core(rows, actual, hero, cards):
    """Mechanics of local builds whose engine is absent from the dated sample."""
    if hero == "PRIEST" and "JAIL_430" in actual and sum(n for _, n in rows) == 20:
        payoffs = actual & {"REV_011", "REV_246"}
        if payoffs:
            return CorePlan("thief-priest", "裂魂复制牧", "value", ("JAIL_430", *sorted(payoffs)))
    if hero == "WARLOCK" and "SW_091" in actual:
        sources = {"LOOT_014", "BOT_447", "SCH_514", "MIS_707"}
        if sum(n for c, n in rows if cards.printing_key(c["id"]) in sources) >= 6:
            return CorePlan("seedlock", "恶魔之种任务术", "value", ("SW_091",))
    if hero == "WARRIOR" and {"REV_018", "DEEP_020", "TID_714"} <= actual:
        reno = actual & {"LOE_011", "WW_0700"}
        if reno and len(actual) == sum(n for _, n in rows):
            return CorePlan("highlander-igneous-warrior", "宇宙火成防战", "control",
                            ("DEEP_020", "TID_714", *sorted(reno)))
    return None
