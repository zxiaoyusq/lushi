from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Scene, TextBox, Vision, normalized


def test_real_valet_hover_locates_title_from_rules_when_title_detection_is_removed():
    # This is the actual final neighbour hover from the failed Anubisath search,
    # not a screenshot of a hovered golden Anubisath.
    image = Image.open(Path(__file__).parent / "fixtures" / "hover_valet_rules_anchor.png")
    vision = Vision()
    detected = vision.read(image)
    rules_only = Scene([b for b in detected.boxes if normalized(b.text) != "景区代泊"])
    result = vision.read_hover_title(image, rules_only, "<b>战吼</b>：<b>发现</b>一张最新扩展包的牌。")
    title = next(b for b in result.boxes if b.text == "景区代泊")
    assert title.score >= .85
    assert .70 < title.y < .80
    assert .48 < title.x < .58
    assert vision.read_hover_title(image, rules_only, "<b>嘲讽</b>。无法攻击。").boxes == []


@pytest.mark.parametrize("box", [
    TextBox("嘲讽", .99, .5, .95, .06, .04),  # ordinary bottom hand label
    TextBox("嘲讽", .99, .5, .85, .06, .012),  # ordinary small print
    TextBox("嘲讽", .84, .5, .85, .06, .03),
    TextBox("嘲", .99, .5, .85, .06, .03),
    TextBox("战吼：抽一张牌", .99, .5, .85, .15, .03),
    TextBox("嘲讽", .99, .1, .85, .06, .03),
])
def test_unrelated_small_low_confidence_or_bottom_text_cannot_anchor_title(box):
    vision = object.__new__(Vision)
    def unexpected(*args, **kwargs):
        pytest.fail("rejected anchor must not call OCR")
    vision.read_card_title = unexpected
    assert vision.read_hover_title(None, Scene([box]), "嘲讽，无法攻击。").boxes == []


def test_rules_anchor_alone_never_supplies_a_title_or_lowers_ocr_threshold():
    vision = object.__new__(Vision)
    calls = []
    def read(image, bounds):
        calls.append(bounds)
        return Scene([])
    vision.read_card_title = read
    scene = Scene([TextBox("嘲讽", .99, .5, .86, .06, .03)])
    assert vision.read_hover_title(None, scene, "嘲讽，无法攻击。").boxes == []
    assert len(calls) == 3
    assert all((top+bottom)/2 < .86 for _, top, _, bottom in calls)


def test_duplicate_rules_lines_and_multiple_regions_keep_search_bounded():
    vision = object.__new__(Vision)
    calls = []
    def read(image, bounds):
        calls.append(bounds)
        return Scene([])
    vision.read_card_title = read
    scene = Scene([TextBox("嘲讽", .99, x, y, .06, .03)
                   for x in (.25, .4, .55, .7) for y in (.85, .87)])
    assert vision.read_hover_title(None, scene, "嘲讽，无法攻击。").boxes == []
    assert len(calls) == 9
