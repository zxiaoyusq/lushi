"""Payment prices require independent local OCR, never a ticket-balance guess."""
import json
from pathlib import Path

from PIL import Image, ImageDraw
import pytest

from lushi.vision import Vision
from lushi.arena import ArenaController


FIXTURES = Path(__file__).parent / "fixtures"
POINT = (.7542317708333334, .8175)


@pytest.fixture(scope="module")
def real_reader():
    return Vision()


@pytest.mark.parametrize("case", json.loads((FIXTURES / "ticket_cost_cases.json").read_text(encoding="utf-8")))
def test_real_ticket_prices_and_non_ticket_start_button(real_reader, case):
    image = Image.open(FIXTURES / case["fixture"])
    result = real_reader.read_ticket_cost(image, case["label_point"])
    assert result == case["expected"]
    if result is not None:
        assert type(result) is int


def recognizer(first, second=None):
    v = object.__new__(Vision)
    outputs = iter([first, first if second is None else second])
    calls = []
    def ocr(pixels, **kwargs):
        calls.append(kwargs)
        return next(outputs), None
    v.ocr = ocr
    return v, calls


@pytest.mark.parametrize("text,score", [("1", .8999), ("1", float("nan")), ("１", .99),
                                       ("①", .99), ("I", .99), ("01", .99),
                                       ("1通票", .99), ("1.0", .99), ("150", .99)])
def test_weak_or_non_ascii_price_cannot_authorize_payment(text, score):
    v, _ = recognizer([[text, score]])
    assert v.read_ticket_cost(Image.new("RGB", (2560, 1334)), POINT) is None


def test_color_and_gray_prices_must_agree():
    v, calls = recognizer([["1", .99]], [["2", .99]])
    assert v.read_ticket_cost(Image.new("RGB", (2560, 1334)), POINT) is None
    assert len(calls) == 2


@pytest.mark.parametrize("text,expected", [("0", 0), ("1", 1), ("2", 2), ("27", 27)])
def test_price_is_read_verbatim_and_caller_must_enforce_one_ticket(text, expected):
    v, calls = recognizer([[text, .99]])
    assert v.read_ticket_cost(Image.new("RGB", (2560, 1334)), POINT) == expected
    assert len(calls) == 2


@pytest.mark.parametrize("point", [None, [], [.75], [.75, .8, .9], [True, .8],
                                   [float("nan"), .8], [.75, float("inf")],
                                   [.75, .46], [.3, .8], [.95, .8]])
def test_invalid_or_balance_label_position_is_rejected_without_ocr(point):
    v, calls = recognizer([["1", .99]])
    assert v.read_ticket_cost(Image.new("RGB", (2560, 1334)), point) is None
    assert calls == []


def test_a_balance_above_the_button_is_never_used_as_a_missing_price():
    image = Image.new("RGB", (2560, 1334))
    draw = ImageDraw.Draw(image)
    draw.rectangle((1800, 580, 2050, 650), fill="white")
    draw.text((1840, 600), "27", fill="black")
    v = object.__new__(Vision)
    def ocr(pixels, **kwargs):
        assert not pixels.any()  # The balance area is outside the price crop.
        return None, None
    v.ocr = ocr
    assert v.read_ticket_cost(image, POINT) is None


def test_real_weak_ten_frame_does_not_override_conflicting_full_price(real_reader):
    image = Image.open(FIXTURES / "ticket_cost_weak_ten.png")
    scene = real_reader.read(image)
    label = next(b for b in scene.boxes if b.text == "通票")
    numeral = next(b for b in scene.boxes if b.text == "10")
    assert label.score >= .90 and numeral.score < .85
    assert ArenaController.ticket_balance(scene) == 24
    assert real_reader.read_ticket_cost(image, (label.x, label.y)) == 1
    # The narrow crop alone must not silently overrule a larger conflicting box.
    assert ArenaController.ticket_payment(
        scene, lambda point: real_reader.read_ticket_cost(image, point)) is None
