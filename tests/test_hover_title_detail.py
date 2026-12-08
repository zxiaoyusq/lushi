"""Native title re-detection supplies evidence, never a card database guess."""
import json
from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Scene, TextBox, Vision


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def native_examples():
    return Vision(), json.loads((FIXTURES / "hover_title_native.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("attempt,expected", [(1, "膨水鳐"), (3, "混沌之眼"), (5, None), (6, "膨水鳐")])
def test_real_native_title_regions_preserve_identity(native_examples, attempt, expected):
    vision, examples = native_examples
    example = next(e for e in examples if e["fixture"] == f"hover_title_native_try{attempt}.png")
    original = TextBox(**example["title"])
    image = Image.open(FIXTURES / example["fixture"])
    result = vision.read_hover_title_detail(image, original)
    if expected is None:
        assert result.boxes == []  # Extra detected text is ambiguous.
    else:
        assert len(result.boxes) == 1
        box = result.boxes[0]
        assert box.text == expected and box.score >= .80
        assert abs(box.x-original.x) < .004
        assert abs(box.y-original.y) < .004
        if expected == "膨水鳐":
            assert original.text == "膨水蟹" and original.score < .80


def seeded_reader(first=None, second=None):
    box = TextBox("膨水蟹", .78, .4267578125, .745, .055338541666666664, .0475)
    title = lambda text, score: TextBox(text, score, .5, .5, .8, .7)
    readings = iter([first or Scene([title("膨水鳐", .88)]),
                     second or Scene([title("膨水鳐", .86)])])
    vision = object.__new__(Vision)
    calls = []
    def read(image):
        calls.append(image.size)
        return next(readings)
    vision.read = read
    return vision, box, calls


def test_fixed_native_crop_is_read_exactly_twice_and_keeps_lower_confidence():
    vision, box, calls = seeded_reader()
    result = vision.read_hover_title_detail(Image.new("RGB", (2560, 1334)), box)
    assert calls == [(183, 85), (183, 85)]
    assert result.boxes[0].score == .86
    assert box.text == "膨水蟹" and box.score == .78


@pytest.mark.parametrize("bad", [Scene([]),
    Scene([TextBox("膨水鳐", .7999, .5, .5)]),
    Scene([TextBox("膨水鳐", float("nan"), .5, .5)]),
    Scene([TextBox("膨水蟹", .99, .5, .5)]),
    Scene([TextBox("膨水", .99, .5, .5)]),
    Scene([TextBox("膨水鳐", .99, .5, .5), TextBox("其它", .99, .5, .8)])])
def test_weak_disagreeing_partial_or_ambiguous_fresh_read_is_rejected(bad):
    vision, box, _ = seeded_reader(second=bad)
    assert vision.read_hover_title_detail(Image.new("RGB", (2560, 1334)), box).boxes == []


@pytest.mark.parametrize("field,value", [("x", float("nan")), ("x", .1), ("x", True),
                                        ("y", .9), ("width", .01), ("height", .02),
                                        ("score", float("inf")), ("text", "水")])
def test_invalid_or_small_seed_cannot_trigger_additional_ocr(field, value):
    vision, box, calls = seeded_reader()
    setattr(box, field, value)
    assert vision.read_hover_title_detail(Image.new("RGB", (2560, 1334)), box).boxes == []
    assert calls == []
