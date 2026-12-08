"""Constructed deck contents for the current player, using the actual queued list."""
from collections import Counter

from . import paladin


def visible_deck_card(cards, entity):
    card = cards.get(entity.card_id)
    if not card:
        return None
    live = card.copy()
    for tag, field in (("ATK", "attack"), ("COST", "cost"), ("HEALTH", "health")):
        if tag in entity.tags:
            live[field] = entity.num(tag, card.get(field, 0))
    if entity.kind:
        live["type"] = entity.kind
    return live


class DeckInventory:
    def __init__(self, cards, deck):
        self.cards = cards
        self.main = Counter({cards.by_dbf[dbf]["id"]: n for dbf, n in deck["cards"]})
        effective = self.main.copy()
        self.setup_copies = {}
        if "JAIL_397" in self.main:
            effective = paladin.starting_deck(cards, deck)
            self.setup_copies["JAIL_397"] = set(effective - self.main)
        if "JAIL_384" in self.main:
            legendaries = {cid: n for cid, n in self.main.items()
                           if cid != "JAIL_384" and cards.get(cid).get("rarity") == "LEGENDARY"}
            effective.update(legendaries)
            self.setup_copies["JAIL_384"] = set(legendaries)
        # Broxigar disappears at the start and comes back to hand, never by drawing him.
        effective.pop("TIME_020", None)
        self.expected = Counter()
        self.printings = {}
        for cid, n in effective.items():
            key = cards.printing_key(cid)
            self.expected[key] += n
            self.printings[key] = cards.get(cid)
        self.unknown_setup = bool(self.main.keys() & {"KAR_096", "GDB_234", "RLK_214"})
        # Soulfinder Azalina's other twenty cards originate in the opponent's list.
        self.copied_opponent_deck = "JAIL_430" in self.main

    @staticmethod
    def remaining(cards, state, inventory, predicate):
        """Upper bound on available targets. None means the evidence cannot bound the pool usefully."""
        owner = state.local_id
        if not owner:
            return None
        opening = state.opening_deck_entities.get(owner)
        stock = inventory.expected.copy() if inventory is not None else Counter()
        known = hidden = 0
        uncertain = (inventory is None or inventory.copied_opponent_deck
                     or inventory.unknown_setup and opening is None)
        for entity in state.entities.values():
            if entity.controller != owner:
                continue
            in_deck = entity.zone == "DECK"
            if not in_deck and entity.zone not in ("HAND", "PLAY", "GRAVEYARD", "SECRET", "REMOVEDFROMGAME"):
                # SETASIDE also holds sideboard cards and Discover offers.
                if entity.zone != "SETASIDE" or opening is None or entity.id not in opening:
                    continue
            key = cards.printing_key(entity.card_id)
            creator_id = entity.num("CREATOR") or entity.num("DISPLAYED_CREATOR")
            creator = state.entities.get(creator_id)
            setup = (inventory.setup_copies.get(creator.card_id, set())
                     if inventory and creator and creator.controller == owner else set())
            planned_copy = bool(setup and (not key or any(cards.printing_key(cid) == key for cid in setup)))
            added = (entity.transformed or entity.num("TRANSFORMED_FROM_CARD") or
                     not planned_copy and (creator_id or entity.num("COPIED_FROM_ENTITY_ID") or
                                           opening is not None and entity.id not in opening))
            if key and not added and stock[key] > 0:
                stock[key] -= 1
            if in_deck:
                card = visible_deck_card(cards, entity)
                if not card:
                    hidden += 1
                    if added or entity.card_id:
                        uncertain = True
                    continue
                known += bool(predicate(card))

        if opening is not None and not hidden:
            return known
        if inventory is None:
            return None
        possible = sum(n for key, n in stock.items() if n and predicate(inventory.printings[key]))
        if opening is not None:
            possible = min(possible, hidden)
        if uncertain and (opening is None or possible < hidden):
            return None
        return known + possible
