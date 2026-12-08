"""Full-width weak digits need independent native evidence, never a lower threshold."""
from difflib import SequenceMatcher
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from lushi.cards import Cards
from lushi.engine import Engine
from lushi.state import Entity, GameState
from lushi.vision import Scene, Vision, normalized


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def real_frames():
    vision = Vision()
    frames = {}
    for name in ("turn16", "turn8", "neighbor"):
        image = Image.open(FIXTURES / f"hover-bronze-20261116-{name}.png")
        frames[name] = (image, vision.read(image))
    return vision, frames


def engine_for(vision, image):
    engine = object.__new__(Engine)
    engine.cards = Cards(data=[dict(id="TIME_056", name="青铜雏龙", type="MINION", cost=3, attack=4, health=1,
                                    text="<b>吸血</b>。<b>圣盾</b>")])
    engine.vision, engine.last_frame = vision, image
    wanted = Entity(60, "TIME_056", "青铜雏龙", dict(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION",
                                                   ZONE_POSITION="1", COST="3", ATK="4", HEALTH="1"))
    other = Entity(61, "OTHER", "食肉格块", dict(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION", ZONE_POSITION="2"))
    return engine, wanted, [wanted, other]


@pytest.mark.parametrize("name", ["turn16", "turn8"])
def test_real_bronze_title_complete_rules_and_all_three_values_identify_card(real_frames, name):
    vision, frames = real_frames
    image, scene = frames[name]
    engine, wanted, hand = engine_for(vision, image)
    title = next(box for box in scene.boxes if box.text == "青铜维龙")
    body = next(box for box in scene.boxes if "吸血" in box.text)
    assert SequenceMatcher(None, normalized(title.text), normalized(wanted.name)).ratio() == .75
    assert vision.read_hover_stats(image, body.x, title.y) == dict(cost=3, attack=4, health=1)
    assert engine.verify_hover_stats(scene, wanted, hand)


def test_real_neighbor_does_not_supply_bronze_evidence(real_frames):
    vision, frames = real_frames
    image, scene = frames["neighbor"]
    engine, wanted, hand = engine_for(vision, image)
    assert not engine.verify_hover_stats(scene, wanted, hand)


def test_real_first_hover_joint_match_avoids_repeated_title_scans(real_frames, monkeypatch):
    vision, frames = real_frames
    image, scene = frames["turn16"]
    engine, wanted, hand = engine_for(vision, image)
    state = GameState()
    state.local_id = 1
    state.entities.update({card.id: card for card in hand})
    reads = []
    engine.read_scene = lambda **kwargs: reads.append(True) or scene
    engine.driver = SimpleNamespace(move=lambda point: None)
    engine.layout = SimpleNamespace(entity=lambda state, eid: (.3842731481, .96))
    engine.pause = lambda seconds: None
    engine.session_file = None
    engine.emit_callback = lambda event: None
    monkeypatch.setattr(vision, "read_hover_title", lambda *args: pytest.fail("already complete joint evidence"))
    assert engine.locate_hand(state, wanted.id) == (.3842731481, .96)
    assert reads == [True]


def digit_reader(health_reads):
    vision = object.__new__(Vision)
    inputs = iter([[["3", .99]], [["3", .99]], [["4", .99]], [["4", .99]], *health_reads])
    shapes = []
    def ocr(pixels, **kwargs):
        shapes.append(pixels.shape)
        assert kwargs == dict(use_det=False, use_cls=False)
        return next(inputs), None
    vision.ocr = ocr
    return vision, shapes


def test_one_narrow_native_pair_must_confirm_same_complete_integer():
    vision, shapes = digit_reader([[["1", .817]], [["1", .557]], [["1", .996]], [["1", .985]]])
    assert vision.read_hover_stats(Image.new("RGB", (1000, 600)), .404296875, .74625) == dict(cost=3, attack=4, health=1)
    assert len(shapes) == 8 and shapes[-2:] == [(33, 22, 3)]*2
    assert shapes[-3] == (99, 78, 3)


@pytest.mark.parametrize("reads", [
    [[["1", .817]], [["1", .557]], [["1", .899]]],
    [[["1", .817]], [["1", .557]], [["1", .99]], [["1", .899]]],
    [[["1", .817]], [["2", .557]]],
    [[["12", .817]], [["12", .557]], [["2", .99]]],
    [[["1", .817]], [["1", .557]], [["7", .99]]],
    [[["1", .817]], [["1", .557]], [["1", .99]], [["7", .99]]],
    [[["1", .817]], [["1", .557]], None],
    [[["1", .817]], [["1", .557]], [["1", float("nan")]]],
    [[["1", .817]], [["1", .557]], [["1", .99], ["2", .99]]],
    [[["1", .499]]],
    [[["1", .817]], [["8/8", .99]]],
    [[["1", .817]], [["１", .99]]],
])
def test_native_recheck_rejects_conflicts_clipped_digits_weak_or_non_badge_text(reads):
    vision, shapes = digit_reader(reads)
    assert vision.read_hover_stats(Image.new("RGB", (1000, 600)), .404296875, .74625) is None
    assert len(shapes) <= 8


def test_other_stats_callers_do_not_opt_into_narrow_recovery():
    vision = object.__new__(Vision)
    calls = []
    def ocr(pixels, **kwargs):
        calls.append(True)
        return [["1", .89]], None
    vision.ocr = ocr
    assert vision.read_card_stats(Image.new("RGB", (1000, 600)), .5) is None
    assert calls == [True]


@pytest.mark.parametrize("change", ["title", "partial_rules", "extra_rules", "wrong_cost", "wrong_attack", "wrong_health"])
def test_real_numbers_cannot_replace_other_required_identity_evidence(real_frames, change):
    from copy import deepcopy
    from lushi.vision import TextBox
    vision, frames = real_frames
    image, original = frames["turn16"]
    scene = deepcopy(original)
    engine, wanted, hand = engine_for(vision, image)
    if change == "title": next(box for box in scene.boxes if box.text == "青铜维龙").text = "其它飞龙"
    if change == "partial_rules": next(box for box in scene.boxes if "吸血" in box.text).text = "吸血"
    if change == "extra_rules": scene.boxes.append(TextBox("抽一张牌。", .99, .404, .89, .08, .03))
    if change == "wrong_cost": wanted.tags["COST"] = "4"
    if change == "wrong_attack": wanted.tags["ATK"] = "5"
    if change == "wrong_health": wanted.tags["HEALTH"] = "2"
    assert not engine.verify_hover_stats(scene, wanted, hand)
