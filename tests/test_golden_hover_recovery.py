"""Golden hand ribbon sampling uses complete, mutually bound evidence."""
from pathlib import Path

from PIL import Image
import pytest

from lushi.vision import Scene, TextBox, Vision, normalized


NAME = "威严的阿努比萨斯"
RULES = "<b>嘲讽</b>\n无法攻击。"
STATS = dict(cost=4, attack=7, health=7)
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def real_frames():
    vision = Vision()
    frames = {}
    for name in ("try3", "try4", "neighbor"):
        image = Image.open(FIXTURES / f"hover-gold-anubisath-20261116-{name}.png")
        frames[name] = (image, vision.read(image))
    return vision, frames


@pytest.mark.parametrize("attempt", ["try3", "try4"])
def test_real_golden_hover_recovers_full_name_with_current_four_seven_seven(real_frames, attempt):
    vision, frames = real_frames
    image, scene = frames[attempt]
    assert not any(normalized(b.text) == NAME for b in scene.boxes)
    old = vision.read_hover_title(image, scene, RULES)
    assert not any(normalized(b.text) == NAME for b in old.boxes)
    recovered = vision.read_hover_title(image, scene, RULES, NAME, STATS)
    title = next(b for b in recovered.boxes if normalized(b.text) == NAME)
    assert title.score >= .90
    # The strict native badge recheck can now validate the first bounded
    # window too; the accepted coordinates still need complete 4/7/7 proof.
    assert any(title.y == pytest.approx(y) for y in (.754, .749, .744))
    assert vision.read_hover_stats(image, title.x, title.y) == STATS


def test_real_neighbor_with_taunt_inside_longer_rules_is_not_anubisath(real_frames):
    vision, frames = real_frames
    image, scene = frames["neighbor"]
    assert any(b.text == "史书守护者" for b in scene.boxes)
    result = vision.read_hover_title(image, scene, RULES, NAME, STATS)
    assert not any(normalized(b.text) == NAME for b in result.boxes)


@pytest.fixture
def sampling():
    vision = object.__new__(Vision)
    scene = Scene([TextBox("嘲讽", .9982, .5423177083, .845, .02995, .0325),
                   TextBox("无法攻击。", .9985, .537109375, .874375, .0599, .03625)])
    calls, stat_calls = [], []
    def read(image, bounds):
        left, top, right, bottom = bounds
        center_y = (top+bottom)/2
        center_x = (left+right)/2
        calls.append((bounds, center_y))
        # This fixture models the actual missed legacy windows. Only the
        # complete rules column's shared center supplies the new title.
        return Scene([TextBox(NAME, .97, center_x, center_y, right-left, bottom-top)]
                     if center_y < .76 and abs(center_x-(.5423177083+.537109375)/2) < .0001 else [])
    def stats(image, x, y):
        stat_calls.append((x, y))
        return dict(STATS) if abs(y-.749) < .0001 else None
    vision.read_card_title = read
    vision.read_hover_stats = stats
    return vision, scene, calls, stat_calls


def test_extra_windows_are_bound_to_top_of_complete_block_not_tallest_line(sampling):
    vision, scene, calls, stat_calls = sampling
    result = vision.read_hover_title(None, scene, RULES, NAME, STATS)
    assert len(result.boxes) == 1 and result.boxes[0].text == NAME
    assert [y for _, y in calls[:3]] == pytest.approx([.874375-offset for offset in (.065, .085, .105)])
    assert [y for _, y in calls[3:]] == pytest.approx([.754, .749])
    assert len(stat_calls) == 2
    assert result.boxes[0].x == pytest.approx((.5423177083+.537109375)/2)


@pytest.mark.parametrize("change", ["missing_line", "extra_line", "wrong_rules", "low_rule", "split_column",
                                    "low_title", "different_title", "partial_title", "wrong_cost", "wrong_attack",
                                    "wrong_health", "missing_live", "invalid_live", "dead_live", "no_stats",
                                    "partial_stats", "bool_stats", "long_rules"])
def test_extra_sampling_requires_all_complete_evidence(sampling, change):
    vision, scene, calls, stat_calls = sampling
    expected, rules = dict(STATS), RULES
    if change == "missing_line": scene.boxes.pop(0)
    if change == "extra_line": scene.boxes.append(TextBox("抽一张牌。", .98, .54, .901, .08, .03))
    if change == "wrong_rules": scene.boxes[1].text = "可以攻击。"
    if change == "low_rule": scene.boxes[1].score = .89
    if change == "split_column": scene.boxes[1].x = .7
    if change in ("low_title", "different_title", "partial_title"):
        original = vision.read_card_title
        def read(*args):
            result = original(*args)
            for title in result.boxes:
                if change == "low_title": title.score = .849
                elif change == "different_title": title.text = "史书守护者"
                else: title.text = "威严的阿努比"
            return result
        vision.read_card_title = read
    if change == "wrong_cost": expected["cost"] = 3
    if change == "wrong_attack": expected["attack"] = 8
    if change == "wrong_health": expected["health"] = 6
    if change == "missing_live": expected.pop("health")
    if change == "invalid_live": expected["cost"] = "4"
    if change == "dead_live": expected["health"] = 0
    if change == "no_stats": vision.read_hover_stats = lambda *args: None
    if change == "partial_stats": vision.read_hover_stats = lambda *args: dict(cost=4, attack=7)
    if change == "bool_stats": vision.read_hover_stats = lambda *args: dict(cost=4, attack=True, health=7)
    if change == "long_rules": rules = "嘲讽。无法攻击。战吼：抽一张牌，并对所有敌人造成一点伤害。"
    assert not vision.read_hover_title(None, scene, rules, NAME, expected).boxes
    assert len(calls) <= 9 + 9


def test_new_windows_never_change_legacy_three_argument_contract(sampling):
    vision, scene, calls, stat_calls = sampling
    assert not vision.read_hover_title(None, scene, RULES).boxes
    assert len(calls) == 3 and stat_calls == []


def test_failed_stats_keep_extra_sampling_bounded_and_do_not_fuse_candidates(sampling):
    vision, scene, calls, stat_calls = sampling
    vision.read_hover_stats = lambda *args: dict(cost=4, attack=7) if args[-1] > .749 else dict(health=7)
    assert not vision.read_hover_title(None, scene, RULES, NAME, STATS).boxes
    assert len(calls) == 6  # Three original and exactly three additional windows.


def test_ocr_or_input_guard_exception_is_not_swallowed(sampling):
    from lushi.driver import EmergencyStop
    vision, scene, calls, stat_calls = sampling
    vision.read_hover_stats = lambda *args: (_ for _ in ()).throw(EmergencyStop("F8"))
    with pytest.raises(EmergencyStop):
        vision.read_hover_title(None, scene, RULES, NAME, STATS)
