from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Vision


def test_rgba_retina_pixels_use_bgr_and_game_relative_coordinates():
    vision = object.__new__(Vision)

    def recognize(pixels):
        assert pixels.shape == (864, 1536, 3)
        assert pixels[0, 0].tolist() == [30, 20, 10]
        assert pixels.flags.c_contiguous
        return [([[384, 216], [768, 216], [768, 432], [384, 432]], "测试卡牌", .99)], None

    vision.ocr = recognize
    frame = Image.new("RGBA", (3072, 1728), (10, 20, 30, 255))
    box, = vision.read(frame).boxes
    assert (box.x, box.y, box.width, box.height) == pytest.approx((.375, .375, .25, .25))


def test_chinese_game_controls_read_from_rgba_fixture():
    with Image.open(Path(__file__).parent / "fixtures" / "hub-20261107.png") as image:
        scene = Vision().read(image.convert("RGBA"))
    assert scene.kind == "hub"
    assert scene.find("传统对战", exact=True, x_min=.35, x_max=.65, y_min=.23, y_max=.60)
    assert scene.find("酒馆战棋", exact=True, x_min=.35, x_max=.65, y_min=.23, y_max=.60)
