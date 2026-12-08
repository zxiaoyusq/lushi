"""Real 2026-11-16 game24 rewind: missing restored water elemental shifted clicks."""
from dataclasses import asdict
from itertools import permutations
import json
from pathlib import Path

import pytest

from lushi.config import Config
from lushi.driver import Layout
from lushi.state import Choice, Entity, GameState, Option, PowerParser


FIXTURES = Path(__file__).parent / "fixtures"


def before_reset():
    raw = json.loads((FIXTURES / "timeline-reset-before-20261116.json").read_text(encoding="utf-8"))
    s = GameState()
    for key, value in raw.items():
        if key == "entities":
            value = {e["id"]: Entity(**e) for e in value}
        elif key == "options":
            value = [Option(**{**o, "subs": [Option(**sub) for sub in o["subs"]]}) for o in value]
        elif key == "choices":
            value = {c["id"]: Choice(**c) for c in value}
        elif key in ("players", "player_names"):
            value = {int(k): v for k, v in value.items()}
        elif key == "played_card_ids":
            value = {int(k): set(v) for k, v in value.items()}
        setattr(s, key, value)
    return PowerParser(s)


def power(p, *rows):
    for row in rows:
        p.feed("D 06:22:23.9089232 GameState.DebugPrintPower() - " + row)


def replay(p):
    for line in (FIXTURES / "timeline-reset-20261116.log").read_text(encoding="utf-8").splitlines():
        p.feed(line)


def test_actual_rewind_restores_five_enemy_slots_and_correct_attack_target():
    p = before_reset()
    s = p.state
    assert s.entity(182).zone == "GRAVEYARD"
    assert [e.id for e in s.group(2, "PLAY", "MINION")] == [66, 185, 181, 183]
    replay(p)
    assert [(e.id, e.num("ZONE_POSITION")) for e in s.group(2, "PLAY", "MINION")] == [
        (66, 1), (185, 2), (181, 3), (182, 4), (183, 5)]
    assert [e.id for e in s.group(1, "PLAY", "MINION")] == [32, 8]
    assert s.entity(182).health == 6
    assert "DAMAGE" not in s.entity(182).tags
    # Actual PNG 2560x1334: previously 181=.53474, a gap between two bodies.
    class Driver:
        def rect(self):
            return 0, 0, 2560, 1334
    layout = Layout(Config(), Driver())
    assert layout.entity(s, 32) == pytest.approx((.4652604166666667, .575))
    assert layout.entity(s, 181) == pytest.approx((.5, .377))
    assert s.options_id == 93 and s.options_valid
    attack = next(o for o in s.options if o.index == 5)
    assert attack.entity_id == 32 and attack.legal and 181 in attack.targets


def test_actual_rewind_keeps_match_identity_and_completed_send_history():
    p = before_reset()
    s = p.state
    identity = (s.game_number, s.local_id, s.players.copy(), s.player_names.copy(), s.game_type,
                s.format_type, s.created, s.turn)
    sends = (s.sent_action_version, s.last_sent_action.copy())
    version = s.options_version
    replay(p)
    assert (s.game_number, s.local_id, s.players, s.player_names, s.game_type,
            s.format_type, s.created, s.turn) == identity
    assert (s.sent_action_version, s.last_sent_action) == sends
    assert s.options_version > version


def test_reset_immediately_invalidates_actions_choices_and_discarded_play_history():
    p = before_reset()
    s = p.state
    assert s.choices and s.played_card_ids and s.options
    old_version = s.options_version
    p.current_option = s.options[0]
    p.current_choice = next(iter(s.choices.values()))
    p.current_entity = 182
    p.pending_tags["DiscardedPlayer"] = {"DAMAGE": "99"}
    power(p, "RESET_GAME")
    assert not s.options_valid and not s.options and s.options_id == -1
    assert s.options_version > old_version
    assert not s.choices and s.local_choice() is None
    assert not s.played_card_ids and not p.pending_tags
    assert p.current_entity == 0 and p.current_option is None and p.current_choice is None
    assert set(s.entities) == {1}
    assert s.game_number == 24 and s.turn == 23


def test_actual_reset_drops_entities_not_present_in_restored_snapshot():
    p = before_reset()
    assert 187 in p.state.entities and 188 in p.state.entities
    replay(p)
    assert 187 not in p.state.entities and 188 not in p.state.entities
    assert not p.state.choices


def test_animation_reset_and_updating_packets_are_ignored():
    p = before_reset()
    original = (p.state.game_number, p.state.options_version, asdict(p.state.entity(182)))
    for line in (FIXTURES / "timeline-reset-20261116.log").read_text(encoding="utf-8").splitlines():
        p.feed(line.replace("GameState.", "PowerTaskList."))
    assert (p.state.game_number, p.state.options_version, asdict(p.state.entity(182))) == original


@pytest.mark.parametrize("prefix", ["", "Entity="])
def test_full_update_replaces_tags_and_explicit_zone_overrides_stale_reference(prefix):
    p = PowerParser()
    p.state.entities[9] = Entity(9, "WATER", "Water", {"ZONE": "GRAVEYARD", "DAMAGE": "6",
                                                      "FROZEN": "1", "ZONE_POSITION": "0"})
    p.state.options_valid = True
    power(p, f"FULL_ENTITY - Updating {prefix}[entityName=Water id=9 zone=GRAVEYARD zonePos=0 cardId=WATER player=2] CardID=WATER",
          "tag=ZONE value=PLAY", "tag=ZONE_POSITION value=4", "tag=HEALTH value=6",
          "tag=CARDTYPE value=MINION", "tag=CONTROLLER value=2", "tag=ENTITY_ID value=9")
    e = p.state.entity(9)
    assert (e.zone, e.num("ZONE_POSITION"), e.health, e.num("FROZEN")) == ("PLAY", 4, 6, 0)
    assert "DAMAGE" not in e.tags and not p.state.options_valid


def test_full_update_can_hide_previous_card_identity_without_retaining_name_or_stats():
    p = PowerParser()
    p.state.entities[9] = Entity(9, "KNOWN", "Known card", {"ATK": "9", "HEALTH": "9"})
    power(p, "FULL_ENTITY - Updating [entityName=UNKNOWN ENTITY [cardType=INVALID] id=9 zone=DECK zonePos=0 cardId= player=2] CardID=",
          "tag=ZONE value=DECK", "tag=CONTROLLER value=2", "tag=ENTITY_ID value=9")
    e = p.state.entity(9)
    assert e.card_id == e.name == "" and "ATK" not in e.tags


@pytest.mark.parametrize("tag_order", list(permutations([
    "tag=ENTITY_ID value=3", "tag=CARDTYPE value=PLAYER", "tag=PLAYER_ID value=2"])))
def test_unknown_bare_player_is_bound_by_explicit_identity_in_any_tag_order(tag_order):
    p = PowerParser()
    p.state.local_id = 1
    power(p, "FULL_ENTITY - Updating NewlyKnownOpponent CardID=", *tag_order,
          "tag=CONTROLLER value=2", "tag=ZONE value=PLAY")
    assert p.state.players[2] == 3
    assert p.state.player_names[2] == "NewlyKnownOpponent"
    assert p.state.names["NewlyKnownOpponent"] == 3
    assert p.state.local_id == 1


@pytest.mark.parametrize("bad_id", ["-1", "0", "unknown", "３"])
def test_unresolved_full_update_never_borrows_previous_entity(bad_id):
    p = PowerParser()
    power(p, "FULL_ENTITY - Creating ID=9 CardID=OLD", "tag=HEALTH value=4",
          "FULL_ENTITY - Updating UnresolvedPlayer CardID=", f"tag=ENTITY_ID value={bad_id}",
          "tag=HEALTH value=99", "TAG_CHANGE Entity=9 tag=ATK value=2")
    assert p.state.entity(9).num("HEALTH") == 4
    assert p.state.entity(9).num("ATK") == 2
    assert not p.pending_full_entity and "UnresolvedPlayer" not in p.state.names


def test_show_entity_remains_a_delta_not_a_full_snapshot():
    p = PowerParser()
    p.state.entities[9] = Entity(9, "CARD", "Card", {"DAMAGE": "2", "FROZEN": "1"})
    power(p, "SHOW_ENTITY - Updating Entity=[entityName=Card id=9 zone=PLAY zonePos=1 cardId=CARD player=1] CardID=CARD",
          "tag=HEALTH value=5")
    assert p.state.entity(9).health == 3
    assert p.state.entity(9).num("FROZEN") == 1


def test_new_create_game_still_advances_game_and_clears_send_history():
    p = before_reset()
    power(p, "RESET_GAME", "CREATE_GAME")
    assert p.state.game_number == 25
    assert p.state.sent_action_version == 0 and not p.state.last_sent_action
