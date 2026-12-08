from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re
import time


@dataclass
class Entity:
    id: int
    card_id: str = ""
    name: str = ""
    tags: dict[str, str] = field(default_factory=dict)
    transformed: bool = False

    def num(self, key: str, default=0) -> int:
        try:
            return int(self.tags.get(key, default))
        except (ValueError, TypeError):
            return default

    @property
    def controller(self): return self.num("CONTROLLER")
    @property
    def zone(self): return self.tags.get("ZONE", "")
    @property
    def kind(self): return self.tags.get("CARDTYPE", "")
    @property
    def health(self): return self.num("HEALTH") - self.num("DAMAGE")


@dataclass
class Option:
    index: int
    kind: str
    entity_id: int = 0
    error: str = "NONE"
    targets: list[int] = field(default_factory=list)
    has_targets: bool = False
    subs: list[Option] = field(default_factory=list)

    @property
    def legal(self): return self.error == "NONE" and (not self.has_targets or bool(self.targets))


@dataclass
class Choice:
    id: int
    player: str
    kind: str
    minimum: int = 0
    maximum: int = 1
    entities: list[int] = field(default_factory=list)
    done: bool = False
    source: int = 0


class GameState:
    def __init__(self):
        self.game_number = 0
        self.reset()

    def reset(self):
        self.game_number += 1
        self.entities: dict[int, Entity] = {}
        self.names: dict[str, int] = {"GameEntity": 1}
        self.players: dict[int, int] = {}
        self.player_names: dict[int, str] = {}
        self.local_id = 0
        self.options: list[Option] = []
        self.options_id = -1
        self.options_version = 0
        self.options_at = 0.0
        self.options_valid = False
        self.sent_action_version = 0
        self.last_sent_action: dict = {}
        # Positive server evidence of cards played from hand this game. A body
        # merely present in PLAY/GRAVEYARD may instead have been summoned.
        self.played_card_ids: dict[int, set[str]] = {}
        self.dead_minion_ids: dict[int, Counter[str]] = {}
        # A full opening snapshot distinguishes an exhausted deck from a partial
        # log, and original entities from newly shuffled cards. Store IDs only.
        self.opening_deck_entities: dict[int, set[int]] = {}
        self.choices: dict[int, Choice] = {}
        self.game_type = ""
        self.format_type = ""
        self.previous_create_clock = ""
        self.create_clock = ""
        self.created = False
        self.last_update = time.monotonic()

    def entity(self, eid: int) -> Entity:
        return self.entities.setdefault(eid, Entity(eid))

    @property
    def game(self): return self.entity(1)
    @property
    def complete(self): return self.game.tags.get("STATE") == "COMPLETE"
    @property
    def turn(self): return self.game.num("TURN")
    @property
    def my_turn(self):
        eid = self.players.get(self.local_id)
        return bool(eid and self.entity(eid).num("CURRENT_PLAYER") == 1)
    @property
    def result(self):
        eid = self.players.get(self.local_id)
        return self.entity(eid).tags.get("PLAYSTATE", "") if eid else ""

    def group(self, controller: int, zone: str, kind: str | None = None) -> list[Entity]:
        return sorted([e for e in self.entities.values() if e.controller == controller and e.zone == zone
                       and (kind is None or e.kind == kind)], key=lambda e: (e.num("ZONE_POSITION"), e.id))

    def mulligan_slots(self, choice):
        """Keep every actual offered slot, including a card whose ID is still hidden."""
        offered = (self.entities.get(eid) for eid in choice.entities)
        return [e for e in offered if e and e.controller == self.local_id and e.zone == "HAND"
                and e.card_id != "GAME_005" and "COIN" not in e.card_id and not e.num("COIN_CARD")]

    def local_choice(self):
        # This interface feeds the card-choice/mulligan executors. TARGET is a
        # board selection, whose candidate owners do not identify the chooser.
        name = self.player_names.get(self.local_id)
        for choice in reversed(list(self.choices.values())):
            if choice.done or choice.kind not in ("GENERAL", "MULLIGAN"):
                continue
            player = choice.player.strip()
            if name and player == name:
                return choice
            # A named opposing/unknown player cannot be reclassified as us just
            # because all targets happen to be cards controlled by our side.
            if player not in ("", "UNKNOWN", "UNKNOWN PLAYER", "UNKNOWN HUMAN PLAYER"):
                continue
            known_owner = next((owner for owner, player_name in self.player_names.items()
                                if player_name == player), None)
            if known_owner is not None:
                if known_owner == self.local_id:
                    return choice
                continue
            candidates = [self.entities.get(e) for e in choice.entities]
            zone = "HAND" if choice.kind == "MULLIGAN" else "SETASIDE"
            if (self.local_id and candidates and all(e is not None and e.controller == self.local_id
                                                    and e.zone == zone and e.card_id for e in candidates)):
                return choice
        return None


class PowerParser:
    """Parse the authoritative GameState stream, never the duplicate animation stream."""
    def __init__(self, state: GameState | None = None):
        self.state = state or GameState()
        self.current_entity = 0
        self.current_option: Option | None = None
        self.current_sub: Option | None = None
        self.current_choice: Choice | None = None
        self.pending_tags: dict[str, dict[str, str]] = {}
        self.pending_full_entity: tuple[str, str, dict[str, str]] | None = None
        self.full_entity_reference = ""

    def reset_timeline(self):
        """A rewind replaces this game's snapshot; it does not start a new game."""
        s = self.state
        # RESET_GAME supplies complete PLAYER/card snapshots, but no new
        # GameEntity/DebugPrintGame identity packet. Keep that identity only.
        s.entities = {1: s.game}
        s.names = {"GameEntity": 1, **{
            name: eid for name, eid in s.names.items() if eid in s.players.values()
        }}
        s.options = []
        s.options_id = -1
        s.options_version += 1
        s.options_at = 0.0
        s.options_valid = False
        s.choices = {}
        # The snapshot cannot prove which earlier plays survive the rewind.
        # Never retain a resolved-effect exemption from the discarded timeline.
        s.played_card_ids = {}
        s.dead_minion_ids.clear()
        s.opening_deck_entities.clear()
        # sent_action_version/last_sent_action describe actual sends, including
        # the play that caused this reset. Preserve them for pending receipts.
        self.pending_tags.clear()
        self.pending_full_entity = None
        self.full_entity_reference = ""
        self.current_entity = 0
        self.current_option = self.current_sub = self.current_choice = None

    def update_full_entity(self, reference: str, card_id: str):
        """FULL_ENTITY Updating is a replacement, unlike SHOW_ENTITY deltas."""
        self.current_entity = 0
        self.pending_full_entity = None
        self.full_entity_reference = reference.strip()
        self.state.options_valid = False
        eid = self.ref(reference)
        if not eid:
            # A bare player name can precede its identity binding. Its explicit
            # ENTITY_ID tag, rather than a name guess, resolves the snapshot.
            self.pending_full_entity = (reference.strip(), card_id, {})
            return
        old = self.state.entity(eid)
        name = old.name if old.card_id == card_id else ""
        self.state.entities[eid] = Entity(eid, card_id, name)
        self.current_entity = eid

    def bind_full_player(self):
        entity = self.state.entity(self.current_entity)
        pid = entity.num("PLAYER_ID")
        if entity.kind != "PLAYER" or pid not in (1, 2):
            return
        self.state.players[pid] = entity.id
        reference = self.full_entity_reference
        if reference and "[" not in reference and not reference.isdigit():
            # Reset snapshots use display names while Choice packets may use
            # the already bound BattleTag. Add an alias, never replace it.
            self.state.names[reference] = entity.id
            if pid not in self.state.player_names:
                self.bind_player(pid, reference)

    def bind_player(self, pid: int, name: str):
        """A player's BattleTag can first appear after DebugPrintGame's unknown name."""
        s = self.state
        eid = s.players.get(pid)
        if not eid:
            return
        s.names[name] = eid
        s.entity(eid).tags.update(self.pending_tags.pop(name, {}))
        if name != "UNKNOWN HUMAN PLAYER":
            s.player_names[pid] = name

    def resolve_player_tag(self, name: str, tag: str) -> int:
        # Only player-specific fields can establish the missing opponent name.
        # Do not infer identity from a minion's unknown bare name or card tags.
        player_tags = {"CURRENT_PLAYER", "MULLIGAN_STATE", "PLAYSTATE", "RESOURCES",
                       "RESOURCES_USED", "TEMP_RESOURCES", "OVERLOAD_OWED", "OVERLOAD_LOCKED"}
        s = self.state
        if tag not in player_tags or "[" in name or len(s.players) != 2 or not s.local_id:
            return 0
        unnamed = [pid for pid in s.players if pid != s.local_id and pid not in s.player_names]
        if len(unnamed) != 1:
            return 0
        pid = unnamed[0]
        self.bind_player(pid, name)
        return s.players[pid]

    def ref(self, value: str) -> int:
        s = self.state
        value = value.strip()
        if not value:
            return 0
        if value.isdigit():
            return int(value)
        if value in s.names:
            return s.names[value]
        match = re.search(r"\bid=(\d+)", value)
        if not match:
            return 0
        eid = int(match[1])
        entity = s.entity(eid)
        card = re.search(r"cardId=([^\s\]]*)", value)
        snapshot_card = card[1] if card else ""
        if snapshot_card and not entity.card_id:
            entity.card_id = snapshot_card
        name = re.search(r"entityName=(.*?)\s+(?:\[cardType=.*?\]\s+)?id=", value)
        if name and name[1].strip() and not name[1].startswith("UNKNOWN") and (not snapshot_card or snapshot_card == entity.card_id):
            entity.name = name[1]
            s.names[name[1]] = eid
        for field, tag in (("player", "CONTROLLER"), ("zone", "ZONE"), ("zonePos", "ZONE_POSITION")):
            m = re.search(rf"\b{field}=([^\s\]]+)", value)
            if m:
                # Entity descriptions are snapshots from before this power batch.
                # A later line can still say zone=DECK after ZONE changed to HAND.
                # Explicit FULL_ENTITY/TAG_CHANGE tags are authoritative.
                entity.tags.setdefault(tag, m[1])
        return eid

    def feed(self, line: str):
        if "GameState." not in line:
            return
        s = self.state
        s.last_update = time.monotonic()
        if "DebugPrintGame()" in line:
            for key, attr in (("GameType", "game_type"), ("FormatType", "format_type")):
                m = re.search(rf"{key}=(\w+)", line)
                if m: setattr(s, attr, m[1])
            m = re.search(r"PlayerID=(\d+), PlayerName=(.+)$", line)
            if m and m[2] != "UNKNOWN HUMAN PLAYER":
                pid, name = int(m[1]), m[2].strip()
                s.player_names[pid] = name
                if not s.local_id:
                    s.local_id = pid
                self.bind_player(pid, name)
            return
        if "DebugPrintPower()" in line:
            data = line.split(" - ", 1)[-1].strip()
            if not data.startswith("tag="):
                self.pending_full_entity = None
                self.full_entity_reference = ""
            if data == "CREATE_GAME":
                previous = s.create_clock
                s.reset()
                s.previous_create_clock = previous
                clock = re.match(r"\S+\s+(\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s", line)
                s.create_clock = clock[1] if clock else ""
                s.created = True
                self.pending_tags.clear()
                self.pending_full_entity = None
                self.current_entity = 0
                self.current_option = self.current_sub = self.current_choice = None
                return
            if data == "RESET_GAME":
                self.reset_timeline()
                return
            m = re.match(r"GameEntity EntityID=(\d+)", data)
            if m:
                self.current_entity = int(m[1]); return
            m = re.match(r"Player EntityID=(\d+) PlayerID=(\d+)", data)
            if m:
                eid, pid = map(int, m.groups())
                s.players[pid] = eid
                s.entity(eid).tags.update(CONTROLLER=str(pid), CARDTYPE="PLAYER")
                self.current_entity = eid
                return
            m = re.match(r"FULL_ENTITY - Creating ID=(\d+) CardID=(\S*)", data)
            if m:
                self.pending_full_entity = None
                self.current_entity = int(m[1])
                s.entity(self.current_entity).card_id = m[2]
                return
            m = re.fullmatch(r"FULL_ENTITY - Updating (?:Entity=)?(.+) CardID=(\S*)", data)
            if m:
                self.update_full_entity(m[1], m[2])
                return
            m = re.match(r"(?:SHOW_ENTITY|CHANGE_ENTITY) - Updating Entity=(.+) CardID=(\S*)", data)
            if m:
                self.current_entity = self.ref(m[1])
                if self.current_entity:
                    entity = s.entity(self.current_entity)
                    if data.startswith("CHANGE_ENTITY") and entity.card_id != m[2]:
                        entity.transformed = True
                    if entity.card_id != m[2]:
                        entity.name = ""
                    entity.card_id = m[2]
                return
            m = re.match(r"(?:TAG_CHANGE Entity=|HIDE_ENTITY - Entity=)(.+) tag=(\S+) value=(\S+)", data)
            if m:
                eid = self.ref(m[1]) or self.resolve_player_tag(m[1], m[2])
                if eid:
                    entity = s.entity(eid)
                    if (m[2] == "ZONE" and entity.zone == "PLAY" and m[3] == "GRAVEYARD"
                            and entity.kind == "MINION" and entity.card_id and entity.controller in (1, 2)):
                        s.dead_minion_ids.setdefault(entity.controller, Counter())[entity.card_id] += 1
                    entity.tags[m[2]] = m[3]
                    if (s.created and eid == s.game.id and m[2] == "STEP" and m[3] == "BEGIN_MULLIGAN"
                            and not s.opening_deck_entities):
                        for owner in s.players:
                            in_deck = s.group(owner, "DECK")
                            in_hand = s.group(owner, "HAND")
                            if len(in_deck) + len(in_hand) >= 30:
                                s.opening_deck_entities[owner] = {e.id for e in in_deck + in_hand}
                    if m[2] == "CURRENT_PLAYER" or (m[2] == "STATE" and m[3] == "COMPLETE"):
                        s.options_valid = False
                else:
                    self.pending_tags.setdefault(m[1], {})[m[2]] = m[3]
                self.current_entity = 0
                return
            m = re.match(r"tag=(\S+) value=(\S+)", data)
            if m and self.pending_full_entity:
                reference, card_id, tags = self.pending_full_entity
                tags[m[1]] = m[2]
                if m[1] == "ENTITY_ID" and m[2].isascii() and m[2].isdigit() and int(m[2]) > 0:
                    eid = int(m[2])
                    s.entities[eid] = Entity(eid, card_id, "", tags)
                    s.names[reference] = eid
                    self.current_entity = eid
                    self.pending_full_entity = None
                    self.bind_full_player()
                return
            if m and self.current_entity:
                s.entity(self.current_entity).tags[m[1]] = m[2]
                if self.full_entity_reference:
                    self.bind_full_player()
                return
            self.pending_full_entity = None
            self.current_entity = 0
            if data.startswith("BLOCK_START"):
                s.options_valid = False
                played = re.match(r"BLOCK_START BlockType=PLAY Entity=\[(.*?)\]\s", data)
                if played:
                    source = played[1]
                    owner = re.search(r"\bplayer=([12])(?:\s|$)", source)
                    card = re.search(r"\bcardId=(\S+)", source)
                    if owner and card and re.search(r"\bzone=HAND(?:\s|$)", source):
                        s.played_card_ids.setdefault(int(owner[1]), set()).add(card[1])
            return
        if "DebugPrintOptions()" in line:
            data = line.split(" - ", 1)[-1].strip()
            s.options_at = time.monotonic()
            m = re.fullmatch(r"id=(\d+)", data)
            if m:
                s.options_id = int(m[1])
                s.options_version += 1
                s.options = []
                s.options_valid = True
                self.current_option = self.current_sub = None
                return
            m = re.match(r"option (\d+) type=(\S+) mainEntity=(.*?) error=(\S+)", data)
            if m:
                opt = Option(int(m[1]), m[2], self.ref(m[3]), m[4])
                s.options.append(opt)
                self.current_option, self.current_sub = opt, None
                # Options also list the opponent's unusable hero and power with
                # REQ_YOUR_TURN. They must never overwrite our known identity.
                if opt.entity_id and opt.error == "NONE" and not s.local_id:
                    owner = s.entity(opt.entity_id).controller
                    if owner in (1, 2): s.local_id = owner
                return
            m = re.match(r"subOption (\d+) entity=(.+) error=(\S+)", data)
            if m and self.current_option:
                sub = Option(int(m[1]), "SUB", self.ref(m[2]), m[3])
                self.current_option.subs.append(sub)
                self.current_sub = sub
                return
            m = re.match(r"target \d+ entity=(.+) error=(\S+)", data)
            opt = self.current_sub or self.current_option
            if m and opt:
                opt.has_targets = True
                eid = self.ref(m[1])
                if m[2] == "NONE" and eid:
                    opt.targets.append(eid)
            return
        if "DebugPrintEntityChoices()" in line:
            data = line.split(" - ", 1)[-1].strip()
            if data.startswith("id="):
                # A malformed/new header must never append its entities to the
                # previous player's choice. Some live packets have TaskList=.
                self.current_choice = None
            m = re.match(r"id=(\d+) Player=(.*?) TaskList=\S* ChoiceType=(\w+) CountMin=(\d+) CountMax=(\d+)", data)
            if m:
                choice = Choice(int(m[1]), m[2], m[3], int(m[4]), int(m[5]))
                s.choices[choice.id] = self.current_choice = choice
                return
            m = re.fullmatch(r"Source=(.+)", data)
            if m and self.current_choice:
                self.current_choice.source = self.ref(m[1])
                return
            m = re.match(r"Entities\[\d+\]=(.+)", data)
            if m and self.current_choice:
                eid = self.ref(m[1])
                if eid: self.current_choice.entities.append(eid)
            return
        if "SendChoices()" in line or "DebugPrintEntitiesChosen()" in line:
            m = re.search(r"\bid=(\d+)", line.split(" - ", 1)[-1])
            if m and int(m[1]) in s.choices:
                s.choices[int(m[1])].done = True
        if "SendOption()" in line:
            fields = {key: int(value) for key, value in re.findall(
                r"\b(selectedOption|selectedSubOption|selectedTarget|selectedPosition)=(-?\d+)", line)}
            if "selectedOption" in fields:
                index = fields["selectedOption"]
                opt = next((item for item in s.options if item.index == index), None)
                sub_index = fields.get("selectedSubOption", -1)
                sub = next((item for item in opt.subs if item.index == sub_index), None) if opt else None
                source = opt.entity_id if opt else 0
                s.sent_action_version += 1
                s.last_sent_action = {
                    "source": source,
                    "target": fields.get("selectedTarget", 0),
                    "kind": opt.kind if opt else "UNKNOWN",
                    "index": index,
                    "sub_index": sub_index,
                    "sub_entity": sub.entity_id if sub else 0,
                    "position": fields.get("selectedPosition", 0),
                    "options_id": s.options_id,
                    "options_version": s.options_version,
                    "matched": opt is not None,
                    "card_id": s.entity(source).card_id if source else "",
                }
            s.options_valid = False
