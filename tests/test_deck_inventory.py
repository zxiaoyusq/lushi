import pytest

from lushi.cards import Cards, decode_deck
from lushi.deck_state import DeckInventory
from lushi.policy import Policy
from lushi.state import Entity, PowerParser
from lushi.strategy_library import DATA_VERSION, LADDER_GUIDES, PURE_PALADIN
from test_strategy_library import position


@pytest.fixture(scope="module")
def cards():
    return Cards(auto_download=False)


def card(state, eid, cid, zone, **tags):
    entity = Entity(eid, cid, tags={"CONTROLLER": "1", "ZONE": zone, **tags})
    state.entities[eid] = entity
    return entity


def test_printed_copies_distinguish_drawn_generated_and_returned_cards(cards):
    state, policy = position("HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    assert policy.remaining_copies(state, ["END_011"]) == 2
    first = card(state, 30, "END_011", "HAND")
    card(state, 31, "END_011", "HAND", CREATOR="99")
    assert policy.remaining_copies(state, ["END_011"]) == 1
    card(state, 32, "END_011", "DECK", CREATOR="99")
    assert policy.remaining_copies(state, ["END_011"]) == 2
    card(state, 33, "END_011", "GRAVEYARD")
    assert policy.remaining_copies(state, ["END_011"]) == 1
    first.tags["ZONE"] = "DECK"
    assert policy.remaining_copies(state, ["END_011"]) == 2


def test_hidden_added_card_and_exhausted_deck_require_distinct_evidence(cards):
    state, policy = position("HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    card(state, 30, "", "DECK")
    assert policy.remaining_copies(state, ["END_011"]) == 2  # Only part of the opening log is known.
    state.opening_deck_entities[1] = {30}
    assert policy.remaining_copies(state, ["END_011"]) == 1
    extra = card(state, 31, "", "DECK", CREATOR="90")
    assert policy.remaining_copies(state, ["LOOT_093"]) is None
    extra.card_id = "LOOT_093"
    assert policy.remaining_copies(state, ["LOOT_093"]) == 1
    extra.tags["CONTROLLER"] = "2"
    assert policy.remaining_copies(state, ["LOOT_093"]) == 0
    state.entity(30).tags["ZONE"] = "GRAVEYARD"
    assert policy.remaining_copies(state, ["END_011"]) == 0
    state.opening_deck_entities.clear()
    assert policy.remaining_copies(state, ["END_011"]) == 2


def test_live_enchantments_apply_to_one_deck_entity_only(cards):
    state, policy = position("HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    # One copy costs four now. The unseen second copy still uses its own printed cost.
    card(state, 30, "END_011", "DECK", COST="4")
    assert policy.remaining_matching(state, lambda c: c["id"] == "END_011" and c["cost"] <= 2) == 1
    assert policy.remaining_matching(state, lambda c: c["id"] == "END_011" and c["cost"] >= 4) == 1


def test_normal_sideboards_and_commander_starting_copies(cards):
    guide = next(g for g in LADDER_GUIDES if g.family == "highlander-hunter")
    decoded = decode_deck(guide.code)
    extra = next(cards.by_dbf[dbf]["id"] for dbf, _, owner in decoded["sideboards"]
                 if cards.by_dbf[owner]["id"] == "ETC_080" and dbf not in dict(decoded["cards"]))
    state = position()
    inventory = DeckInventory(cards, decoded)
    assert extra not in inventory.main
    assert DeckInventory.remaining(cards, state, inventory, lambda c: c["id"] == extra) == 0
    state, policy = position("HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    assert sum(policy.starting_deck.values()) == 30 and "JAIL_328" not in policy.starting_deck
    assert policy.remaining_copies(state, ["JAIL_328"]) == 10
    card(state, 35, "JAIL_397", "DECK")
    card(state, 36, "JAIL_328", "HAND", DISPLAYED_CREATOR="35")
    card(state, 37, "JAIL_328", "SETASIDE")  # The draft selection itself.
    assert policy.remaining_copies(state, ["JAIL_328"]) == 9
    state.game_type = "GT_ARENA"
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    assert policy.starting_deck is None and policy.deck_match is None
    assert policy.remaining_copies(state, ["JAIL_328"]) is None


def test_key_matches_verified_printings_and_does_not_merge_names(cards):
    assert cards.same_printing("CORE_ICC_038", "ICC_038")
    assert cards.same_printing("TTN_908", "LEG_TTN_908")
    assert cards.same_printing("CORE_EDR_004_2026", "CORE_EDR_004")
    sample = {"name": "同名", "collectible": True, "type": "MINION", "cardClass": "MAGE"}
    other = Cards(data=[dict(sample, id="EX1_A", cost=2), dict(sample, id="CORE_EX1_A", cost=3),
                        dict(sample, id="TEST_A", cost=2)])
    assert not other.same_printing("CORE_EX1_A", "EX1_A")
    assert not other.same_printing("TEST_A", "EX1_A")
    state, policy = position("HERO_04"), Policy(cards)
    policy.bind_deck(state, DATA_VERSION, PURE_PALADIN.code)
    card(state, 34, "ICC_038", "HAND")
    assert policy.remaining_copies(state, ["ICC_038", "CORE_ICC_038"]) == 1


def test_starting_entities_and_transformation_reset_with_the_timeline():
    parser = PowerParser()
    def feed(text):
        parser.feed("D 12:00:00 GameState.DebugPrintPower() - " + text)
    feed("CREATE_GAME")
    feed("Player EntityID=2 PlayerID=1")
    for eid in range(30, 60):
        card(parser.state, eid, "", "DECK")
    feed("TAG_CHANGE Entity=1 tag=STEP value=BEGIN_MULLIGAN")
    assert parser.state.opening_deck_entities[1] == set(range(30, 60))
    feed("CHANGE_ENTITY - Updating Entity=30 CardID=END_011")
    assert parser.state.entity(30).transformed
    feed("RESET_GAME")
    assert not parser.state.opening_deck_entities and not parser.state.entity(30).transformed


def test_death_counts_include_destruction_and_resurrection_without_counting_discards():
    parser = PowerParser()
    def zone(eid, value):
        parser.feed(f"D 12:00:00 GameState.DebugPrintPower() - TAG_CHANGE Entity={eid} tag=ZONE value={value}")
    for eid, cid, old_zone in ((20, "SW_075", "PLAY"), (21, "SW_075", "HAND"), (22, "SW_075", "PLAY")):
        card(parser.state, eid, cid, old_zone, CARDTYPE="MINION")
    parser.state.entity(22).tags["CONTROLLER"] = "2"
    zone(20, "GRAVEYARD")
    zone(20, "GRAVEYARD")
    zone(21, "GRAVEYARD")
    zone(22, "GRAVEYARD")
    zone(20, "PLAY")
    zone(20, "GRAVEYARD")
    assert parser.state.dead_minion_ids == {1: {"SW_075": 2}, 2: {"SW_075": 1}}
    parser.reset_timeline()
    assert parser.state.dead_minion_ids == {}
