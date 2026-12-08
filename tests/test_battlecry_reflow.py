from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import time

from PIL import Image
import pytest

from lushi.cards import Cards
from lushi.config import Config
from lushi.driver import EmergencyStop, Layout
from lushi.engine import Engine
from lushi.policy import Action
from lushi.state import Entity, GameState, Option
from lushi.vision import Scene, TextBox, Vision


FIXTURE = Path(__file__).parent / "fixtures" / "battlecry-reflow-20261116.json"


def real_state(engine=None):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    state = GameState()
    state.entities = {e["id"]: Entity(**e) for e in data["entities"]}
    for key in ("local_id", "game_number", "options_version", "options_id", "sent_action_version"):
        setattr(state, key, data[key])
    state.players = {int(k): v for k, v in data["players"].items()}
    state.options = [Option(**o) for o in data["options"]]
    state.options_valid = True
    if engine is not None:
        engine.follower.parser.state = state
    return state, Cards(data=data["cards"])


def action():
    return Action("play", source=23, target=29, option_index=4, reason="酒仙战吼")


def prompt():
    return Scene([TextBox("个友方随从移回手牌，", .947, .931, .588),
                  TextBox("并使其获得+2/+2。", .937, .921, .618)])


@pytest.fixture
def engine(tmp_path):
    e = Engine(Config(install_dir=str(tmp_path), mode="casual"))
    e.cards = real_state()[1]
    e.clicks = []
    e.driver = SimpleNamespace(click=lambda point, right=False: e.clicks.append((point, right)),
                              move=lambda p: None, rect=lambda: (0, 0, 2560, 1334))
    e.layout = Layout(e.config, e.driver)
    e.pause = lambda seconds: None
    e.follower.poll = lambda: None
    e.locate_hand = lambda state, eid: (.60, .96)
    e.last_frame = Image.new("RGB", (10, 10))
    e.scene = prompt()
    e.read_scene = lambda **kwargs: e.scene
    e.vision = SimpleNamespace(read=lambda image: e.scene)
    return e


def test_real_three_minions_reflow_target_to_four_slots_without_mutating_log(engine):
    state, _ = real_state(engine)
    original = deepcopy(state.entities)
    old = engine.layout.entity(state, 29)
    assert old == (.5, .575)
    assert Engine.execute(engine, state, action())
    assert engine.clicks[1][0][0] > engine.layout.entity(state, 20)[0]
    assert engine.clicks[2][0] == pytest.approx((.4652604166666667, .575))
    assert state.entities == original and state.entity(23).zone == "HAND"
    assert engine.battlecry_placement["board"] == (27, 29, 20)
    assert engine.battlecry_placement["position"] == 3


def board_state(count):
    state = GameState()
    state.local_id = 1
    for i in range(count):
        state.entity(i+10).tags.update(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION", ZONE_POSITION=str(i+1))
    state.entity(90).tags.update(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION")
    return state


@pytest.mark.parametrize("count", range(1, 7))
@pytest.mark.parametrize("dimensions", [(2560, 1334), (1920, 1080), (1024, 768)])
def test_explicit_right_placement_always_beyond_every_existing_slot(engine, count, dimensions):
    state = board_state(count)
    engine.driver.rect = lambda: (0, 0, *dimensions)
    point, position, ids = engine.layout.minion_placement(state, 90)
    assert position == count and ids == tuple(range(10, 10+count))
    assert point[0] > max(engine.layout.entity(state, eid)[0] for eid in ids)
    for eid in ids:
        target = engine.layout.entity_after_insertion(state, eid, 90, position)
        assert target[0] < engine.layout.entity(state, eid)[0]


@pytest.mark.parametrize("position", range(7))
def test_six_minion_insertion_accounts_for_actual_index_not_assumed_append(engine, position):
    state = board_state(6)
    for index, eid in enumerate(range(10, 16)):
        expected_index = index + int(index >= position)
        point = engine.layout.entity_after_insertion(state, eid, 90, position)
        assert point == engine.layout.row(expected_index, 7, .575, .075, .5)


@pytest.mark.parametrize("change", ["full", "missing_position", "opponent_source", "source_play", "source_spell"])
def test_invalid_placement_is_rejected(engine, change):
    state = board_state(7 if change == "full" else 3)
    if change == "missing_position": state.entity(11).tags["ZONE_POSITION"] = "4"
    if change == "opponent_source": state.entity(90).tags["CONTROLLER"] = "2"
    if change == "source_play": state.entity(90).tags["ZONE"] = "PLAY"
    if change == "source_spell": state.entity(90).tags["CARDTYPE"] = "SPELL"
    with pytest.raises(ValueError):
        engine.layout.minion_placement(state, 90)


def set_pending(engine, state):
    engine.pending = dict(action=action(), version=state.options_version, at=time.monotonic()-8, retries=0,
                          game=state.game_number, generation=engine.follower.generation, turn=state.turn,
                          sent_version=state.sent_action_version, confirmed=False)


def test_pending_preview_retries_only_target_without_cancel_or_second_source(engine):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    set_pending(engine, state)
    engine.locate_hand = lambda *args: pytest.fail("already previewed source cannot be played twice")
    assert not engine.check_pending(state)
    assert len(engine.clicks) == 4
    assert engine.clicks[-1] == engine.clicks[-2]
    assert not any(right for _, right in engine.clicks)
    assert engine.pending["retries"] == 1


@pytest.mark.parametrize("change", ["generation", "game", "options", "turn", "source", "target", "board", "sent",
                                     "source_play", "not_legal", "missing_prompt", "wrong_number", "low_ocr", "gray"])
def test_retry_requires_same_unsent_action_and_visible_pending_prompt(engine, change):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    engine.clicks.clear()
    selected = action()
    if change == "generation": engine.follower.generation += 1
    if change == "game": state.game_number += 1
    if change == "options": state.options_version += 1
    if change == "turn": state.game.tags["TURN"] = str(state.turn+1)
    if change == "source": selected.source = 20
    if change == "target": selected.target = 27
    if change == "board": state.entity(20).tags["ZONE"] = "GRAVEYARD"
    if change == "sent": state.sent_action_version += 1
    if change == "source_play": state.entity(23).tags["ZONE"] = "PLAY"
    if change == "not_legal": state.options[0].targets.remove(29)
    if change == "missing_prompt": engine.scene = Scene([])
    if change == "wrong_number": engine.scene.boxes[1].text = "并使其获得+3/+3。"
    if change == "low_ocr": engine.scene.boxes[0].score = .8
    if change == "gray": engine.vision.read = lambda image: Scene([])
    with pytest.raises(RuntimeError):
        engine.finish_battlecry_target(state, selected)
    assert engine.clicks == []


@pytest.mark.parametrize("change", ["sent", "board"])
def test_ocr_window_log_change_prevents_target_click(engine, change):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    engine.clicks.clear()
    def vision(image):
        if change == "sent":
            state.sent_action_version += 1
        else:
            state.entity(20).tags["ZONE"] = "GRAVEYARD"
        return engine.scene
    engine.vision.read = vision
    with pytest.raises(RuntimeError, match="点击前局面"):
        engine.finish_battlecry_target(state, action())
    assert engine.clicks == []


def test_matching_send_arriving_during_retry_ocr_clears_preview_without_click(engine):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    set_pending(engine, state)
    engine.clicks.clear()
    def vision(image):
        state.sent_action_version += 1
        state.entity(23).tags["ZONE"] = "PLAY"
        state.last_sent_action = dict(matched=True, source=23, target=29, kind="POWER", index=4, sub_index=-1)
        return engine.scene
    engine.vision.read = vision
    engine.finish_battlecry_target(state, action())
    assert engine.pending["confirmed"] and engine.battlecry_placement is None
    assert engine.clicks == []


def test_server_receipt_clears_provisional_board(engine):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    set_pending(engine, state)
    state.sent_action_version += 1
    state.last_sent_action = dict(matched=True, source=23, target=29, kind="POWER", index=4, sub_index=-1)
    engine.verify_sent(state)
    assert engine.pending["confirmed"] and engine.battlecry_placement is None


def test_option_refresh_clears_provisional_board_without_claiming_success(engine):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    set_pending(engine, state)
    state.options_version += 1
    assert engine.check_pending(state)
    assert engine.pending is None and engine.battlecry_placement is None


def test_target_f8_is_never_caught_or_retried(engine):
    state, _ = real_state(engine)
    Engine.execute(engine, state, action())
    engine.clicks.clear()
    engine.driver.click = lambda *args: (_ for _ in ()).throw(EmergencyStop("F8"))
    with pytest.raises(EmergencyStop):
        engine.finish_battlecry_target(state, action())
    assert engine.clicks == []


@pytest.mark.parametrize("target_zone,target_owner,target_kind", [("HAND", 1, "MINION"), ("PLAY", 2, "MINION"), ("PLAY", 1, "HERO")])
def test_other_target_layout_paths_are_preserved(engine, target_zone, target_owner, target_kind):
    state, _ = real_state(engine)
    state.entity(29).tags.update(ZONE=target_zone, CONTROLLER=str(target_owner), CARDTYPE=target_kind)
    calls = []
    engine.locate_hand = lambda state, eid: calls.append(eid) or (.4, .95)
    engine.layout.entity = lambda state, eid: (.65, .4)
    Engine.execute(engine, state, action())
    assert engine.battlecry_placement is None
    assert engine.clicks[1][0] == tuple(engine.config.points["board_drop"])
    assert engine.clicks[-1][0] == ((.4, .95) if target_zone == "HAND" else (.65, .4))
    assert calls == ([23, 29] if target_zone == "HAND" else [23])


def test_real_pending_battlecry_image_independently_matches_card_effect(engine):
    state, _ = real_state(engine)
    image = Image.open(FIXTURE.with_suffix(".png"))
    vision = Vision()
    for variant in (image, image.convert("L").convert("RGB")):
        assert engine.battlecry_prompt_visible(vision.read(variant), state.entity(23))
