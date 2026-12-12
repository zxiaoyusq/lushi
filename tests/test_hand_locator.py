from types import SimpleNamespace
import pytest
from lushi.config import Config
from lushi.engine import Engine
from lushi.state import GameState
from lushi.vision import Scene, TextBox


def title(text, x=.46, y=.70, height=.035, confidence=.99):
    return TextBox(text, confidence, x, y, .15, height)


def setup_locator(names, scenes, start=(.50, .95)):
    state = GameState()
    state.local_id = 1
    for index, name in enumerate(names):
        card = state.entity(index+10)
        card.name = name
        card.card_id = f"CARD_{index}"
        card.tags.update(CONTROLLER="1", ZONE="HAND", ZONE_POSITION=str(index+1))
    engine = Engine(Config())
    moves, reads, events = [], [], []
    engine.driver = SimpleNamespace(move=moves.append)
    engine.layout = SimpleNamespace(entity=lambda state, eid: start)
    engine.pause = lambda seconds: None
    engine.emit_callback = events.append
    sequence = iter(scenes)
    last = scenes[-1]

    def read(save=False):
        reads.append(save)
        return next(sequence, last)

    engine.read_scene = read
    return engine, state, moves, reads, events


def test_verified_hover_returns_original_hitbox_not_preview_title():
    start = (.48, .95)
    preview = title("迷时战刃", x=.58, y=.67)
    engine, state, moves, _, _ = setup_locator(["迷时战刃", "盛宴之角"], [Scene([preview])], start)
    result = engine.locate_hand(state, 10)
    assert result == start
    assert result != (preview.x, preview.y)
    assert moves[-1] == start


def test_long_card_name_ocr_typo_is_accepted_only_as_unique_best_match():
    engine, state, _, reads, events = setup_locator(
        ["第一道阿古斯传送门", "盛宴之角", "迷时战刃"],
        [Scene([title("第一道阿古斯传送们")])])
    assert engine.locate_hand(state, 10) == (.50, .95)
    assert len(reads) == 1
    assert any("画面核对手牌" in item.get("message", "") for item in events)


def test_similarly_named_portals_are_not_guessed_from_ambiguous_ocr():
    engine, state, _, reads, _ = setup_locator(
        ["第三道阿古斯传送门", "第四道阿古斯传送门"],
        [Scene([title("第X道阿古斯传送门")])])
    with pytest.raises(RuntimeError, match="无法在画面核对手牌"):
        engine.locate_hand(state, 10)
    assert reads[-1] is True


def test_duplicate_neighbour_name_uses_nearest_slot_for_correction():
    engine, state, moves, reads, _ = setup_locator(
        ["盛宴之角", "迷时战刃", "盛宴之角", "恐怖收割"],
        [Scene([title("盛宴之角")]), Scene([title("恐怖收割")])])
    result = engine.locate_hand(state, 13)
    # The duplicate at index 2 is one slot from desired index 3. Index 0 is three away.
    assert result == pytest.approx((.552, .95))
    assert len(reads) == 2
    assert moves[-1] == result


def test_unrecognized_hand_stops_without_any_click():
    engine, state, moves, reads, events = setup_locator(["恐怖收割"], [Scene([])])
    with pytest.raises(RuntimeError, match="停止以防错牌"):
        engine.locate_hand(state, 10)
    assert reads[-1] is True
    assert moves[-1] == (.92, .68)
    assert not any("画面核对手牌" in item.get("message", "") for item in events)


def test_low_confidence_title_does_not_authorize_play():
    engine, state, _, _, _ = setup_locator(["恐怖收割"], [Scene([title("恐怖收割", confidence=.5)])])
    with pytest.raises(RuntimeError):
        engine.locate_hand(state, 10)


def test_small_unhovered_wanted_title_does_not_override_larger_neighbour_preview():
    engine, state, _, reads, _ = setup_locator(
        ["恐怖收割", "迷时战刃"],
        [Scene([title("恐怖收割", y=.93, height=.01), title("迷时战刃", y=.68, height=.035)]),
         Scene([title("恐怖收割", y=.68, height=.035)])])
    result = engine.locate_hand(state, 10)
    assert len(reads) == 2
    assert result == pytest.approx((.448, .95))


def test_small_unhovered_title_alone_is_not_enough_to_confirm():
    engine, state, _, reads, _ = setup_locator(
        ["恐怖收割"], [Scene([title("恐怖收割", y=.90, height=.010)])])
    with pytest.raises(RuntimeError, match="无法在画面核对手牌"):
        engine.locate_hand(state, 10)
    assert reads[-1] is True


@pytest.mark.parametrize("effect, y", [("空灵魂。", .899), ("虚空灵魂", .832)])
def test_spell_mentioning_another_hand_card_is_not_its_title(effect, y):
    # Mac, 960 x 600. The rightmost spell grants the intended spell.
    wrong = Scene([title("虚空冲击", x=.606, y=.737, height=.034),
                   title(effect, x=.599, y=y, height=.026)])
    correct = Scene([title("虚空灵魂", x=.52, y=.737, height=.034)])
    engine, state, _, reads, _ = setup_locator(["虚空灵魂", "虚空冲击"], [wrong, correct], (.57, .96))
    engine.verify_hover_rules = lambda *_: pytest.fail("a different title rules out this card")
    assert engine.locate_hand(state, 10) == pytest.approx((.518, .96))
    assert len(reads) == 2


def test_effect_line_below_title_region_is_never_a_title():
    engine, state, *_ = setup_locator(["虚空灵魂"], [Scene([title("空灵魂。", y=.899, height=.026)])])
    with pytest.raises(RuntimeError, match="无法在画面核对手牌"):
        engine.locate_hand(state, 10)
