"""Strict package-only recovery using actual pre/post-hover screenshots."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from lushi.arena import ArenaController
from lushi.cards import Cards
from lushi.vision import Scene, TextBox, Vision


FIXTURES = Path(__file__).parent / "fixtures"
CARD = dict(id="VAC_938", name="粗暴的猢狲", type="MINION", collectible=True,
            cost=3, attack=2, health=4, text="每当其他友方海盗攻击时，使其获得+1/+1。")


def scenes():
    before = Scene([TextBox("包含卡牌：", .998, .493, .242, .061, .029),
                    TextBox("3", .993, .438, .397, .013, .021),
                    TextBox("粗暴的猫孙", .779, .485, .396, .072, .025)])
    after = deepcopy(before)
    after.boxes[2].text = "粗暴的"
    after.boxes.extend([
        TextBox("粗暴的湖", .989, .70833, .4275, .1055, .0625),
        TextBox("每当其他友方海盗攻", .995, .7109, .535, .1484, .04),
        TextBox("击时，使其获", .997, .7109, .5706, .1003, .0413),
        TextBox("得+1/+1。", .985, .7064, .6069, .069, .0413),
    ])
    return before, after


@pytest.fixture
def recovery():
    before, after = scenes()
    vision = SimpleNamespace(
        recognition_characters=lambda: set("粗暴的湖猫孙其他友方海盗攻击时使其获得"),
        package_hover_changed=lambda *args: True,
        read_package_hover_stats=lambda *args: dict(cost=3, attack=2, health=4),
        read=lambda image: after,
    )
    controller = object.__new__(ArenaController)
    controller.engine = SimpleNamespace(cards=Cards(data=[CARD]), vision=vision, emit=lambda *args, **kwargs: None)
    image = Image.new("RGB", (256, 134))
    def run():
        return controller.recover_package_hover(before, image, after, image, before.boxes[2], .396, 3, "VAC_933")
    return controller, vision, before, after, run


def test_only_missing_alphabet_run_can_be_compressed_or_substituted():
    alphabet = set("粗暴的湖猫孙")
    for seen in ("粗暴的", "粗暴的湖", "粗暴的猫孙"):
        assert ArenaController.package_title_matches(CARD["name"], seen, alphabet)
    for seen in ("粗的暴湖", "组暴的猫孙", "粗暴猫孙", "粗暴的猫孙子", "暴的猫孙"):
        assert not ArenaController.package_title_matches(CARD["name"], seen, alphabet)
    assert not ArenaController.package_title_matches(CARD["name"], "粗暴的湖", alphabet | set("猢狲"))
    assert not ArenaController.package_title_matches("粗暴猢狲", "粗暴湖", alphabet)
    assert not ArenaController.package_title_matches("粗暴的猢狲龖", "粗暴的", alphabet)


def test_three_supported_glyphs_plus_full_independent_evidence_identify_unique_card(recovery):
    *_, run = recovery
    assert run()["id"] == "VAC_938"


@pytest.mark.parametrize("change", ["old_popup", "no_pixel_change", "missing_alphabet", "alphabet_covers_name",
    "known_title_mismatch", "original_row_mismatch", "hover_row_mismatch", "two_titles", "left_main",
    "short_title", "weak_title", "missing_rule_line", "extra_rule_line", "wrong_rule_number", "weak_rule",
    "wrong_row_cost", "missing_cost", "wrong_stats", "partial_stats", "typed_stats", "unknown_stats",
    "ambiguous_card", "main_card", "gray_conflict", "gray_title_conflict", "gray_position", "no_heading"])
def test_recovery_rejects_missing_conflicting_or_unbound_evidence(recovery, change):
    controller, vision, before, after, run = recovery
    if change == "old_popup": before.boxes.append(after.boxes[3])
    if change == "no_pixel_change": vision.package_hover_changed = lambda *args: False
    if change == "missing_alphabet": vision.recognition_characters = lambda: set()
    if change == "alphabet_covers_name": vision.recognition_characters = lambda: set(CARD["name"])
    if change == "known_title_mismatch": after.boxes[3].text = "组暴的湖"
    if change == "original_row_mismatch": before.boxes[2].text = "组暴的猫孙"
    if change == "hover_row_mismatch": after.boxes[2].text = "组暴的"
    if change == "two_titles": after.boxes.append(after.boxes[3])
    if change == "left_main": after.boxes[3].x = .3
    if change == "short_title": after.boxes[3].height = .02
    if change == "weak_title": after.boxes[3].score = .8
    if change == "missing_rule_line": after.boxes.pop()
    if change == "extra_rule_line": after.boxes.append(TextBox("抽一张牌", .99, .71, .62, .10, .02))
    if change == "wrong_rule_number": after.boxes[-1].text = "得+2/+2。"
    if change == "weak_rule": after.boxes[-1].score = .89
    if change == "wrong_row_cost": after.boxes[1].text = "4"
    if change == "missing_cost": after.boxes[1].text = "无法识别"
    if change == "wrong_stats": vision.read_package_hover_stats = lambda *args: dict(cost=3, attack=2, health=5)
    if change == "partial_stats": vision.read_package_hover_stats = lambda *args: dict(cost=3, attack=2)
    if change == "typed_stats": vision.read_package_hover_stats = lambda *args: dict(cost="3", attack=2, health=4)
    if change == "unknown_stats": vision.read_package_hover_stats = lambda *args: None
    if change == "ambiguous_card": controller.engine.cards = Cards(data=[CARD, dict(CARD, id="different")])
    if change == "main_card": controller.engine.cards = Cards(data=[dict(CARD, id="VAC_933")])
    if change == "no_heading": after.boxes[0].text = "另一界面"
    if change.startswith("gray_"):
        gray = deepcopy(after)
        if change == "gray_conflict": gray.boxes[-1].text = "得+2/+2。"
        elif change == "gray_title_conflict": gray.boxes[3].text = "粗暴的猫"
        else: gray.boxes[3].x += .02
        vision.read = lambda image: gray
    assert run() is None


@pytest.mark.parametrize("suffix", ["", "-035948", "-040545"])
def test_real_pair_and_loaded_model_alphabet_recover_the_actual_support(suffix):
    before = Image.open(FIXTURES / f"package-monkey-before-20261116{suffix}.png")
    after = Image.open(FIXTURES / f"package-monkey-hover-20261116{suffix}.png")
    vision = Vision()
    first, second = vision.read(before), vision.read(after)
    row = next(b for b in first.boxes if .45 < b.x < .6 and .38 < b.y < .42)
    controller = object.__new__(ArenaController)
    controller.engine = SimpleNamespace(cards=Cards(auto_download=False), vision=vision, emit=lambda *args, **kwargs: None)
    assert not set("猢狲") & vision.recognition_characters()
    card = controller.recover_package_hover(first, before, second, after, row, .396, 3, "VAC_933")
    assert card["id"] == "VAC_938"
    assert vision.package_hover_changed(before, after, .396)
    assert not vision.package_hover_changed(before, after, .303)
    assert not vision.package_hover_changed(before, after, .349)
    assert not vision.package_hover_changed(after, after, .396)
    assert not vision.package_hover_changed(before, before, .396)
    assert not vision.package_hover_changed(after, before, .396)


def test_low_full_frame_title_needs_fresh_high_confidence_consensus(recovery):
    controller, vision, before, after, run = recovery
    title = after.boxes[3]
    title.score, title.text = .7491, "粗暴的湖孙"
    calls = []
    def detail(image, anchor):
        calls.append(anchor)
        return Scene([TextBox("粗暴的湖", .934, anchor.x, anchor.y, anchor.width, anchor.height)])
    vision.read_package_hover_title_detail = detail
    assert run()["id"] == "VAC_938"
    assert len(calls) == 1


@pytest.mark.parametrize("color_score", [.7491, .90985])
def test_disagreeing_full_frame_titles_use_one_shared_union_crop(recovery, color_score):
    controller, vision, before, after, run = recovery
    color = after.boxes[3]
    color.text, color.score, color.width, color.height = "粗暴的湖孙", color_score, .10546875, .060
    gray = deepcopy(after)
    gray.boxes[3].text, gray.boxes[3].score = "粗暴的湖", .98896
    gray.boxes[3].width, gray.boxes[3].height = .1067708333, .0625
    vision.read = lambda image: gray
    anchors, stats_titles = [], []
    def detail(image, anchor):
        anchors.append(anchor)
        return Scene([TextBox("粗暴的湖", .9463, anchor.x, anchor.y, anchor.width, anchor.height)])
    vision.read_package_hover_title_detail = detail
    vision.read_package_hover_stats = lambda image, title: stats_titles.append(title) or dict(cost=3, attack=2, health=4)
    assert run()["id"] == "VAC_938"
    assert len(anchors) == 1
    assert anchors[0].width == pytest.approx(gray.boxes[3].width)
    assert anchors[0].height == pytest.approx(gray.boxes[3].height)
    assert stats_titles[0].x == anchors[0].x and stats_titles[0].height == anchors[0].height


def test_title_geometry_conflict_rejects_before_local_reread(recovery):
    controller, vision, before, after, run = recovery
    gray = deepcopy(after)
    gray.boxes[3].x += .02
    gray.boxes[3].text = "粗暴的猫"
    vision.read = lambda image: gray
    vision.read_package_hover_title_detail = lambda *args: pytest.fail("not the same title")
    events = []
    controller.engine.emit = lambda *args, **kwargs: events.append(kwargs)
    assert run() is None
    assert events[-1]["reason"] == "彩色与灰度标题位置不一致"


def test_native_read_failure_emits_precise_reason_and_propagates_errors(recovery):
    controller, vision, before, after, run = recovery
    after.boxes[3].score = .7491
    events = []
    controller.engine.emit = lambda *args, **kwargs: events.append(kwargs)
    vision.read_package_hover_title_detail = lambda *args: Scene([])
    assert run() is None
    assert events[-1]["reason"] == "同一原生标题框的双色复读未达成高置信一致"
    from lushi.driver import EmergencyStop
    vision.read_package_hover_title_detail = lambda *args: (_ for _ in ()).throw(EmergencyStop("F8"))
    with pytest.raises(EmergencyStop):
        run()


@pytest.mark.parametrize("change", ["empty", "low", "wrong_known", "two"])
def test_local_title_cannot_bypass_high_confidence_and_known_characters(recovery, change):
    controller, vision, before, after, run = recovery
    title = after.boxes[3]
    title.score = .7491
    fresh = TextBox("粗暴的湖", .934, title.x, title.y, title.width, title.height)
    if change == "low": fresh.score = .899
    if change == "wrong_known": fresh.text = "组暴的湖"
    vision.read_package_hover_title_detail = lambda *args: Scene([] if change == "empty" else
                                                                [fresh, fresh] if change == "two" else [fresh])
    assert run() is None


@pytest.mark.parametrize("change", ["none", "gray_low", "color_low", "different", "split", "left_main", "tiny", "weak_anchor"])
def test_native_package_title_requires_two_complete_agreeing_reads(change):
    vision = object.__new__(Vision)
    title = TextBox("粗暴的湖孙", .7491, .70866, .4275, .10612, .0625)
    first = TextBox("粗暴的湖", .934, .5, .5)
    second = TextBox("粗暴的湖", .959, .5, .5)
    if change == "gray_low": second.score = .899
    if change == "color_low": first.score = .899
    if change == "different": second.text = "粗暴的猫"
    if change == "left_main": title.x = .3
    if change == "tiny": title.height = .02
    if change == "weak_anchor": title.score = .64
    responses = iter([Scene([first, first] if change == "split" else [first]), Scene([second])])
    vision.read = lambda image: next(responses)
    result = vision.read_package_hover_title_detail(Image.new("RGB", (2560, 1334)), title)
    if change == "none":
        assert result.boxes[0].text == "粗暴的湖" and result.boxes[0].score == .934
        assert (result.boxes[0].x, result.boxes[0].y, result.boxes[0].width, result.boxes[0].height) == (
            title.x, title.y, title.width, title.height)
    else:
        assert not result.boxes


def test_package_badge_reader_requires_correct_tooltip_geometry():
    vision = object.__new__(Vision)
    calls = []
    vision._read_stats_regions = lambda *args: calls.append(args) or dict(cost=3, attack=2, health=4)
    title = scenes()[1].boxes[3]
    assert vision.read_package_hover_stats(None, title) == dict(cost=3, attack=2, health=4)
    assert calls[0][2:] == (.035, .08)
    for x, y in ((.3, .4275), (.7083, .7), (.5, .4275)):
        bad = deepcopy(title); bad.x, bad.y = x, y
        assert vision.read_package_hover_stats(None, bad) is None
