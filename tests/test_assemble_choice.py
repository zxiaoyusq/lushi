"""Server packet and frozen-image regressions; never drive the live game."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from lushi.cards import Cards
from lushi.config import Config
from lushi.engine import Engine
from lushi.driver import EmergencyStop
from lushi.policy import Action
from lushi.state import Choice, Entity, GameState, PowerParser
from lushi.vision import Scene, TextBox, Vision


FIXTURE = Path(__file__).parent / "fixtures" / "assemble-choice-20261116.json"


def real_state():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    state = GameState()
    state.local_id = data["local_id"]
    state.player_names = {state.local_id: "Local", 3-state.local_id: "Enemy"}
    state.entities = {e["id"]: Entity(**e) for e in data["entities"]}
    choice = Choice(**data["choice"])
    state.choices[choice.id] = choice
    return state, Cards(data=data["cards"])


def panel():
    # Actual OCR boxes from the stopped 02:48:16 screenshot. No donor title or
    # order is used: full split rules uniquely identify each component.
    return Scene([
        TextBox("选择一项替换", .997, .485, .114),
        TextBox("战吼：如果你控制着", .998, .286, .432),
        TextBox("其他机械，", .966, .281, .46),
        TextBox("发现一张机械牌。", .993, .281, .558),
        TextBox("流放：", .999, .483, .448),
        TextBox("抽一张牌。", .997, .480, .554),
        TextBox("突袭。亡语：", .981, .680, .446),
        TextBox("对所有敌方随从造", .998, .682, .544),
        TextBox("成1点伤害。", .999, .678, .573),
        TextBox("隐藏", .972, .251, .728),
        TextBox("拼装", .999, .487, .728),
    ])


def preview(scene, eid):
    scene = deepcopy(scene)
    text = {96: "战吼：如果你控制着其他机械，", 97: "发现一张机械牌。",
            98: "突袭。亡语：", 99: "对所有敌方随从造成1点伤害。"}[eid]
    scene.boxes[4 if eid in (96, 98) else 5].text = text
    return scene


@pytest.fixture
def engine(tmp_path):
    e = Engine(Config(install_dir=str(tmp_path), mode="casual"))
    e.cards = real_state()[1]
    e.clicks = []
    e.driver = SimpleNamespace(click=e.clicks.append, move=lambda p: None)
    e.pause = lambda seconds: None
    e.follower.poll = lambda: None
    e.layout = SimpleNamespace(choice=lambda *args: pytest.fail("assemble has no ordinary card slots"))
    e.last_frame = Image.new("RGB", (10, 10))
    e.scene = panel()
    e.read_scene = lambda: e.scene
    e.vision = SimpleNamespace(read=lambda image: e.scene)
    return e


def action(eid, state):
    return Action("choice", source=eid, choice_index=state.local_choice().entities.index(eid))


@pytest.mark.parametrize("eid,point", [(96, (.286, .432)), (97, (.281, .558)),
                                       (98, (.680, .446)), (99, (.682, .544))])
def test_real_packet_maps_each_effect_not_discover_index(engine, eid, point):
    state, _ = real_state()
    # Deliberately permute packet order: actual IDs and text still map correctly.
    state.local_choice().entities = [99, 96, 98, 97]
    def click(p):
        engine.clicks.append(p)
        if len(engine.clicks) == 1:
            engine.scene = preview(engine.scene, eid)
    engine.driver.click = click
    assert Engine.execute(engine, state, action(eid, state))
    assert engine.clicks == [point, (.487, .728)]
    # Await server receipt; do not toggle the component if no receipt arrived.
    assert not state.local_choice().done
    Engine.execute(engine, state, action(eid, state))
    assert engine.clicks == [point, (.487, .728)]


def test_visible_donor_columns_can_be_reversed(engine):
    state, _ = real_state()
    for box in engine.scene.boxes:
        if .2 < box.x < .37 and .38 < box.y < .63:
            box.x += .4
        elif .6 < box.x < .77 and .38 < box.y < .63:
            box.x -= .4
    def click(p):
        engine.clicks.append(p)
        engine.scene = preview(engine.scene, 98)
    engine.driver.click = click
    Engine.execute(engine, state, action(98, state))
    assert engine.clicks[0] == pytest.approx((.280, .446))


@pytest.mark.parametrize("change", ["opponent", "unknown", "target", "done", "no_source", "old_source",
    "wrong_creator", "output_owner", "output_hand", "already_assembled", "missing_part", "duplicate_part",
    "both_flags", "wrong_action", "no_title", "no_button", "missing_effect", "wrong_effect", "low_effect",
    "wrong_middle", "gray_disagrees", "gray_geometry"])
def test_unconfirmed_assemble_never_clicks(engine, change):
    state, _ = real_state()
    choice = state.local_choice()
    selected = action(97, state)
    if change == "opponent": choice.player = "Enemy"
    if change == "unknown": choice.player = "UNKNOWN HUMAN PLAYER"
    if change == "target": choice.kind = "TARGET"
    if change == "done": choice.done = True
    if change == "no_source": choice.source = 0
    if change == "old_source": choice.source = 30
    if change == "wrong_creator": state.entity(96).tags["CREATOR"] = "30"
    if change == "output_owner": state.entity(95).tags["CONTROLLER"] = "1"
    if change == "output_hand": state.entity(95).tags["ZONE"] = "HAND"
    if change == "already_assembled": state.entity(95).tags["ASSEMBLED_MINION"] = "1"
    if change == "missing_part": choice.entities.pop()
    if change == "duplicate_part": choice.entities[-1] = 98
    if change == "both_flags": state.entity(97).tags["CRAFTABLE_SECOND_HALF_DBID"] = "1"
    if change == "wrong_action": selected.choice_index = 0
    if change == "no_title": engine.scene.boxes.pop(0)
    if change == "no_button": engine.scene.boxes.pop()
    if change == "missing_effect": engine.scene.boxes.pop(2)
    if change == "wrong_effect": engine.scene.boxes[3].text = "发现一张法术牌。"
    if change == "low_effect": engine.scene.boxes[3].score = .8
    if change == "wrong_middle": engine.scene.boxes[5].text = "抽两张牌。"
    if change.startswith("gray_"):
        gray = deepcopy(engine.scene)
        if change == "gray_disagrees": gray.boxes[3].text = "发现一张法术牌。"
        else: gray.boxes[-1].x -= .03
        engine.vision.read = lambda image: gray
    with pytest.raises(RuntimeError, match="已停止输入"):
        Engine.execute(engine, state, selected)
    assert engine.clicks == []


def test_preview_must_show_only_selected_half_before_confirmation(engine):
    state, _ = real_state()
    def click(p):
        engine.clicks.append(p)
        # Wrong half was changed. No Assemble confirmation may follow.
        engine.scene = preview(engine.scene, 98)
    engine.driver.click = click
    with pytest.raises(RuntimeError, match="预览未确认"):
        Engine.execute(engine, state, action(97, state))
    assert engine.clicks == [(.281, .558)]


def test_unchanged_preview_does_not_repeat_part_or_confirm(engine):
    state, _ = real_state()
    with pytest.raises(RuntimeError, match="预览未确认"):
        Engine.execute(engine, state, action(97, state))
    assert engine.clicks == [(.281, .558)]


def test_resume_selected_preview_only_confirms(engine):
    state, _ = real_state()
    engine.scene = preview(engine.scene, 97)
    Engine.execute(engine, state, action(97, state))
    assert engine.clicks == [(.487, .728)]


def test_server_timeout_between_component_and_confirm_stops_input(engine):
    state, _ = real_state()
    choice = state.local_choice()
    engine.follower.poll = lambda: setattr(choice, "done", True) if engine.clicks else None
    Engine.execute(engine, state, action(97, state))
    assert engine.clicks == [(.281, .558)]
    assert not engine.assemble_submitted


def test_server_choice_during_first_ocr_stops_before_component(engine):
    state, _ = real_state()
    choice = state.local_choice()
    engine.follower.poll = lambda: setattr(choice, "done", True)
    Engine.execute(engine, state, action(97, state))
    assert engine.clicks == []


@pytest.mark.parametrize("failure", [EmergencyStop("F8"), RuntimeError("input failure")])
@pytest.mark.parametrize("where", ["capture", "confirm"])
def test_input_and_capture_failures_never_retry_assemble(engine, failure, where):
    state, _ = real_state()
    captures = []
    def read_scene():
        captures.append(True)
        if len(engine.clicks) == 1 and where == "capture":
            raise failure
        return engine.scene
    def click(p):
        engine.clicks.append(p)
        if len(engine.clicks) == 2:
            raise failure
        engine.scene = preview(engine.scene, 97)
    engine.read_scene = read_scene
    engine.driver.click = click
    with pytest.raises(type(failure), match=str(failure)):
        Engine.execute(engine, state, action(97, state))
    assert len(engine.clicks) == (1 if where == "capture" else 2)
    assert len(captures) == 2
    assert not engine.assemble_submitted


def test_server_choice_during_confirm_ocr_stops_before_confirm(engine):
    state, _ = real_state()
    choice = state.local_choice()
    def click(p):
        engine.clicks.append(p)
        engine.scene = preview(engine.scene, 97)
    def read_scene():
        if engine.clicks:
            choice.done = True
        return engine.scene
    engine.read_scene = read_scene
    engine.driver.click = click
    Engine.execute(engine, state, action(97, state))
    assert engine.clicks == [(.281, .558)]


def test_source_parser_is_bound_to_current_packet_and_legacy_choice_compatible():
    p = PowerParser()
    prefix = "D 02:47:59.7123134 GameState.DebugPrintEntityChoices() - "
    for line in ["id=4 Player=Local TaskList=122 ChoiceType=GENERAL CountMin=1 CountMax=1",
                 "Source=[entityName=细心的护育者 id=60 zone=HAND zonePos=4 cardId=BE_262 player=2]",
                 "Entities[0]=[entityName=A3型机械金刚 id=96 zone=SETASIDE zonePos=0 cardId=CORE_LOE_039 player=2]"]:
        p.feed(prefix+line)
    assert p.state.choices[4].source == 60
    p.feed(prefix+"id=bad Player=Enemy TaskList=124 ChoiceType=GENERAL CountMin=1 CountMax=1")
    p.feed(prefix+"Source=90")
    assert p.state.choices[4].source == 60
    p.feed(prefix+"id=5 Player=Local TaskList=123 ChoiceType=GENERAL CountMin=1 CountMax=1")
    assert p.state.choices[5].source == 0
    assert Choice(4, "Local", "GENERAL", 1, 1, [96], True).source == 0


def test_actual_server_choice_replaces_opposite_masked_half_and_closes_choice():
    state, cards = real_state()
    assert state.entity(99).num("CRAFTABLE_FIRST_HALF_DBID") == 1
    parser = PowerParser(state)
    result = FIXTURE.with_name("assemble-result-20261116.log").read_text(encoding="utf-8")
    assert "SendChoices" not in result  # Server completion, not our successful click.
    for line in result.splitlines():
        parser.feed(line)
    assert state.local_choice() is None
    output = state.entity(95)
    assert output.num("CRAFTABLE_FIRST_HALF_DBID") == 0
    assert output.num("CRAFTABLE_SECOND_HALF_DBID") == cards.get("CORE_WC_701")["dbfId"]
    assert output.num("ASSEMBLED_MINION") == 1 and output.zone == "HAND"
    assert (output.num("COST"), output.num("ATK"), output.num("HEALTH"), output.num("OUTCAST")) == (1, 1, 1, 1)


def test_frozen_real_image_has_all_six_exact_effect_blocks(engine):
    image = Image.open(FIXTURE.with_suffix(".png"))
    vision = Vision()
    state, _ = real_state()
    donor, base, expected, selected, part = engine.assemble_context(state, state.local_choice(), action(99, state))
    for variant in (image, image.convert("L").convert("RGB")):
        columns, button = engine.assemble_panel(vision.read(variant))
        assert columns[0][0] == donor["CORE_LOE_039"]
        assert columns[1][0] == base
        assert columns[2][0] == donor["CORE_WC_701"]
        assert button == pytest.approx((.487, .728), abs=.005)
    assert expected == ("流放", "对所有敌方随从造成1点伤害")
    assert selected == "CORE_WC_701" and part == 1
