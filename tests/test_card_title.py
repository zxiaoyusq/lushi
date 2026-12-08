from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Vision


def test_golden_title_real_ocr_recognizes_line_detector_missed():
    image = Image.open(Path(__file__).parent / "fixtures" / "golden_anubisath_title.png")
    scene = Vision().read_card_title(image, (0, 0, 1, 1))
    assert len(scene.boxes) == 1
    assert scene.boxes[0].text == "威严的阿努比萨斯"
    assert scene.boxes[0].score >= .95


def title_reader(results):
    vision = object.__new__(Vision)
    calls = []
    queue = iter(results)
    def recognize(pixels, **kwargs):
        calls.append((pixels.shape, kwargs))
        return next(queue), None
    vision.ocr = recognize
    return vision, calls


def test_title_requires_independent_reads_and_preserves_client_coordinates():
    vision, calls = title_reader([[["测试卡牌", .98]], [["测试卡牌", .91]]])
    scene = vision.read_card_title(Image.new("RGB", (1000, 600)), (.2, .3, .4, .4))
    assert len(calls) == 2
    assert all(shape == (180, 600, 3) for shape, _ in calls)
    assert all(kwargs == {"use_det": False, "use_cls": False} for _, kwargs in calls)
    box, = scene.boxes
    assert (box.x, box.y, box.width, box.height) == pytest.approx((.3, .35, .2, .1))
    assert box.score == .91


@pytest.mark.parametrize("results", [
    [None],
    [[["测试卡牌", .84]]],
    [[["测试卡牌", float("nan")]]],
    [[["", .99]]],
    [[["测试卡牌", .98]], [["另一张牌", .99]]],
    [[["测试卡牌", .98]], None],
    [[["测试卡牌", .98], ["另一行", .99]]],
])
def test_missing_low_confidence_or_disagreeing_title_does_not_authorize_card(results):
    vision, _ = title_reader(results)
    assert vision.read_card_title(Image.new("RGB", (300, 60)), (0, 0, 1, 1)).boxes == []


def test_invalid_title_region_is_rejected_before_ocr():
    vision, calls = title_reader([])
    with pytest.raises(ValueError):
        vision.read_card_title(Image.new("RGB", (300, 60)), (-.1, 0, .8, 1))
    assert calls == []
