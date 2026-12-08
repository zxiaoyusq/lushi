from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from lushi.cards import Cards
from lushi.engine import Engine
from lushi.state import Entity, GameState
from lushi.vision import Scene, TextBox, Vision


def probe(vision=None):
    e = object.__new__(Engine)
    e.cards = Cards(data=[{"id": "BE_193", "text": "<b>剧毒</b>"}])
    e.last_frame = Image.new("RGB", (1000, 600))
    e.stats_reads = []
    def read(*args):
        e.stats_reads.append(args)
        return {"cost": 1, "attack": 1, "health": 2}
    e.vision = vision or SimpleNamespace(read_hover_stats=read, read_hover_title=lambda *args: Scene([]))
    wanted = Entity(56, "BE_193", "膨水鳐", dict(CARDTYPE="MINION", ZONE="HAND", CONTROLLER="1",
                                               ZONE_POSITION="1", COST="1", ATK="1", HEALTH="2"))
    other = Entity(57, "other", "未知旅客", dict(CARDTYPE="MINION", ZONE="HAND", CONTROLLER="1", ZONE_POSITION="2"))
    scene = Scene([TextBox("膨水蟹", .82764, .413737, .745, .05404, .0475),
                   TextBox("剧毒", .999348, .416341, .861875, .02799, .03375),
                   TextBox("野兽", .995, .415365, .926875, .02995, .03125)])
    return e, wanted, [wanted, other], scene


@pytest.fixture(scope="module")
def actual_hover_frames():
    vision = Vision()
    frames = []
    for attempt in range(1, 7):
        image = Image.open(Path(__file__).parent / "fixtures" / f"hover_puffer_try{attempt}.png")
        frames.append((image, vision.read(image)))
    return vision, frames


@pytest.mark.parametrize("attempt", range(1, 7))
def test_real_six_failed_hover_frames_identify_only_actual_puffer(actual_hover_frames, attempt):
    vision, frames = actual_hover_frames
    e, wanted, hand, _ = probe(vision)
    e.last_frame, scene = frames[attempt-1]
    assert e.verify_hover_stats(scene, wanted, hand) is (attempt == 1)


def test_real_hover_badges_read_one_one_two_with_unchanged_strict_digit_ocr(actual_hover_frames):
    vision, frames = actual_hover_frames
    image, scene = frames[0]
    title = next(b for b in scene.boxes if b.text == "膨水蟹")
    body = next(b for b in scene.boxes if b.text == "剧毒")
    assert vision.read_hover_stats(image, body.x, title.y) == {"cost": 1, "attack": 1, "health": 2}


@pytest.mark.parametrize("missing", ["COST", "ATK", "HEALTH"])
def test_missing_live_stat_is_not_filled_from_catalog(missing):
    e, wanted, hand, scene = probe()
    wanted.tags.pop(missing)
    assert not e.verify_hover_stats(scene, wanted, hand)
    assert e.stats_reads == []


@pytest.mark.parametrize("tag,value", [("COST", "2"), ("ATK", "2"), ("HEALTH", "3"), ("DAMAGE", "1"),
                                      ("COST", "?"), ("ATK", True), ("HEALTH", ""), ("DAMAGE", "?")])
def test_buffed_damaged_or_invalid_live_stats_cannot_match_printed_base_values(tag, value):
    e, wanted, hand, scene = probe()
    wanted.tags[tag] = value
    assert not e.verify_hover_stats(scene, wanted, hand)


def test_near_title_competes_with_every_other_hand_name():
    e, wanted, hand, scene = probe()
    hand[1].name = "膨水鳖"
    assert not e.verify_hover_stats(scene, wanted, hand)
    assert e.stats_reads == []


def test_weak_title_needs_independent_detail_read_before_joint_verification():
    e, wanted, hand, scene = probe()
    scene.boxes[0].score = .79
    calls = []
    def detail(image, box):
        calls.append((image, box))
        return Scene([TextBox("膨水鳐", .84, box.x, box.y, box.width, box.height)])
    e.vision.read_hover_title_detail = detail
    assert e.verify_hover_stats(scene, wanted, hand)
    assert calls == [(e.last_frame, scene.boxes[0])]
    assert len(e.stats_reads) == 1


@pytest.mark.parametrize("text,confidence", [("膨水鳐", .79), ("狗头人矿工", .99)])
def test_detail_title_still_requires_confidence_and_independent_name(text, confidence):
    e, wanted, hand, scene = probe()
    scene.boxes[0].score = .79
    e.vision.read_hover_title_detail = lambda image, box: Scene([
        TextBox(text, confidence, box.x, box.y, box.width, box.height)])
    assert not e.verify_hover_stats(scene, wanted, hand)
    assert e.stats_reads == []


@pytest.mark.parametrize("change", ["no-title", "weak-title", "different-title", "partial-rules", "extra-rules",
                                   "separate-column", "small-rules", "spell", "not-hand"])
def test_all_three_visual_evidence_types_and_minion_identity_are_required(change):
    e, wanted, hand, scene = probe()
    if change == "no-title": scene.boxes.pop(0)
    elif change == "weak-title": scene.boxes[0].score = .79
    elif change == "different-title": scene.boxes[0].text = "膨火蟹"
    elif change == "partial-rules": e.cards = Cards(data=[{"id": "BE_193", "text": "剧毒，无法攻击。"}])
    elif change == "extra-rules": scene.boxes.append(TextBox("战吼：抽一张牌", .99, .416, .895, .1, .03))
    elif change == "separate-column": scene.boxes[1].x = .6
    elif change == "small-rules": scene.boxes[1].height = .012
    elif change == "spell": wanted.tags["CARDTYPE"] = "SPELL"
    elif change == "not-hand": wanted.tags["ZONE"] = "PLAY"
    assert not e.verify_hover_stats(scene, wanted, hand)
    assert e.stats_reads == []


@pytest.mark.parametrize("stats", [None, {}, {"cost": 1, "attack": 1}, {"cost": True, "attack": 1, "health": 2},
                                   {"cost": "1", "attack": 1, "health": 2}])
def test_incomplete_or_non_integer_ocr_stats_are_rejected(stats):
    e, wanted, hand, scene = probe()
    e.vision.read_hover_stats = lambda *args: stats
    assert not e.verify_hover_stats(scene, wanted, hand)


def test_locate_hand_uses_joint_fallback_only_after_ordinary_checks_fail():
    e, wanted, hand, scene = probe()
    state = GameState()
    state.local_id = 1
    state.entities.update({card.id: card for card in hand})
    e.driver = SimpleNamespace(move=lambda point: None)
    e.layout = SimpleNamespace(entity=lambda state, eid: (.405, .96))
    e.pause = lambda seconds: None
    e.read_scene = lambda save=False: scene
    e.session_file = None
    events = []
    e.emit_callback = events.append
    assert e.locate_hand(state, wanted.id) == (.405, .96)
    assert len(e.stats_reads) == 1
    assert any("三项当前数值" in event.get("message", "") for event in events)


def test_hover_stats_out_of_frame_or_invalid_anchor_is_not_read():
    vision = object.__new__(Vision)
    vision.ocr = lambda *args, **kwargs: pytest.fail("invalid crop must not reach OCR")
    image = Image.new("RGB", (1000, 600))
    assert vision.read_hover_stats(image, .4, .85) is None
    assert vision.read_hover_stats(image, float("nan"), .745) is None
