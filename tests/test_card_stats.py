from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Vision, Scene, TextBox


@pytest.fixture(scope="module")
def real_vision():
    return Vision()


@pytest.mark.parametrize("fixture,x,expected", [
    ("draft_puffer_stats.png", .552, {"cost": 1, "attack": 1, "health": 2}),
    ("draft_bronze_stats.png", .552, {"cost": 3, "attack": 4, "health": 1}),
    ("draft_bronze_stats.png", .282, {"cost": 8, "attack": 8, "health": 8}),
    ("draft_puffer_stats.png", .416, None),  # spell has no printed attack or health
])
def test_printed_stats_from_real_draft_frames(real_vision, fixture, x, expected):
    image = Image.open(Path(__file__).parent / "fixtures" / fixture)
    assert real_vision.read_card_stats(image, x) == expected


def test_signature_frame_three_badges_are_read_independently(real_vision):
    image = Image.open(Path(__file__).parent / "fixtures" / "draft-signature-20261116-015442.png")
    assert real_vision.read_signature_card_stats(image, .552) == {"cost": 3, "attack": 7, "health": 2}


@pytest.mark.parametrize("tight, accepted", [
    ([None, None, 2], True), ([None, None, None], False), ([2, None, 3], False),
])
def test_shorter_draft_badges_need_full_width_and_consistent_second_read(tight, accepted):
    vision = object.__new__(Vision)
    readings = iter([2, *tight])
    def read(image, x, **dimensions):
        health = next(readings)
        return {"cost": 1, "attack": 1, "health": health} if health else None
    vision.read_card_stats = read
    stats = vision.read_draft_badge_detail(None, .282)
    assert stats == ({"cost": 1, "attack": 1, "health": 2} if accepted else None)


def mock_reader(results):
    vision = object.__new__(Vision)
    queue = iter(results)
    calls = []
    def recognize(pixels, **kwargs):
        calls.append((pixels.shape, kwargs))
        return next(queue), None
    vision.ocr = recognize
    return vision, calls


def test_stats_require_six_unrestricted_independent_reads_and_return_ints():
    vision, calls = mock_reader([[[text, .97]] for text in ("10", "10", "0", "0", "12", "12")])
    result = vision.read_card_stats(Image.new("RGB", (1000, 600)), .552)
    assert result == {"cost": 10, "attack": 0, "health": 12}
    assert all(type(value) is int for value in result.values())
    assert len(calls) == 6
    assert all(kwargs == {"use_det": False, "use_cls": False} for _, kwargs in calls)


@pytest.mark.parametrize("readings", [
    [None],
    [[["1", .89]]],
    [[["1", float("nan")]]],
    [[["1", .98]], [["2", .98]]],
    [[["O", .99]]],
    [[["④", .99]]],
    [[["１", .99]]],
    [[["1x", .99]]],
    [[["-1", .99]]],
    [[["1", .99], ["2", .99]]],
    [[["1", .99]], [["1", .99]], None],  # known mana cannot fill missing attack
    [[["1", .99]], [["1", .99]], [["2", .99]], [["2", .99]], None],
])
def test_unreadable_ambiguous_or_non_ascii_digits_never_become_stats(readings):
    vision, _ = mock_reader(readings)
    assert vision.read_card_stats(Image.new("RGB", (1000, 600)), .552) is None


@pytest.mark.parametrize("x", [-.1, 1, float("nan"), True, "0.552"])
def test_invalid_card_column_is_rejected_before_ocr(x):
    vision, calls = mock_reader([])
    with pytest.raises(ValueError):
        vision.read_card_stats(Image.new("RGB", (1000, 600)), x)
    assert calls == []


@pytest.mark.parametrize("readings", [
    [[["3", .99]], [["4", .99]]],
    [[["3", .89]]],
    [[["3", .99]], [["3", .99]], [["7", .99]], [["7", .99]], None],
])
def test_signature_stats_reject_disagreement_low_confidence_and_missing_health(readings):
    vision, _ = mock_reader(readings)
    assert vision.read_signature_card_stats(Image.new("RGB", (1000, 600)), .552) is None


def test_real_complex_title_native_agreement_and_stats_consensus(real_vision):
    image = Image.open(Path(__file__).parent / "fixtures" / "draft-puffer-20261116-020731.png")
    scene = real_vision.read(image)
    title = next(b for b in scene.boxes if b.text == "膨水鲜")
    native = real_vision.read_draft_title_detail(image, title)
    assert len(native.boxes) == 1 and native.boxes[0].text == "膨水蟹"
    assert native.boxes[0].score >= .80
    assert real_vision.read_card_stats(image, .416) is None
    assert real_vision.read_card_stats_consensus(image, .416) == {"cost": 1, "attack": 1, "health": 2}


@pytest.mark.parametrize("values,accepted", [
    ([None, None, None, (1, 1, 2), (1, 1, 2)], True),
    ([None, None, None, None, (1, 1, 2)], False),
    ([None, None, (1, 1, 3), (1, 1, 2), (1, 1, 2)], False),
])
def test_stats_consensus_needs_two_complete_agreements_and_no_conflict(values, accepted):
    vision = object.__new__(Vision)
    results = iter(None if v is None else dict(zip(("cost", "attack", "health"), v)) for v in values)
    calls = []
    vision.read_card_stats = lambda image, x: calls.append(x) or next(results)
    result = vision.read_card_stats_consensus(None, .416)
    assert (result == {"cost": 1, "attack": 1, "health": 2}) if accepted else result is None
    assert len(calls) == 5 and min(calls) >= .414 and max(calls) <= .418


@pytest.mark.parametrize("readings", [
    [[("膨水蟹", .84)], [("膨水鳐", .95)]],
    [[("膨水蟹", .799)]],
    [[("膨水", .99)]],
    [[("膨水蟹", .99), ("野兽", .99)]],
])
def test_native_draft_reader_rejects_color_gray_disagreement_or_incomplete_title(readings):
    vision = object.__new__(Vision)
    outputs = iter(Scene([TextBox(text, score, .5, .5, .7, .7) for text, score in row]) for row in readings)
    vision.read = lambda image: next(outputs)
    anchor = TextBox("膨水鲜", .749, .416, .369, .04, .0375)
    assert vision.read_draft_title_detail(Image.new("RGB", (1000, 600)), anchor).boxes == []
