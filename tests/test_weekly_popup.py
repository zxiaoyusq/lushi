"""Observed weekly notification must not grant arena-entry or reward clicks."""
import json
from pathlib import Path

import pytest
from PIL import Image

from lushi.vision import Scene, TextBox, Vision
from test_arena import controller, box, completed_arena


FIXTURES = Path(__file__).parent / "fixtures"


def recorded(name="weekly-popup-20261116"):
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return Scene([TextBox(**item) for item in data["boxes"]])


def test_real_weekly_popup_and_hub_images():
    vision = Vision()
    weekly = vision.read(Image.open(FIXTURES / "weekly-popup-20261116.png"))
    hub = vision.read(Image.open(FIXTURES / "hub-20261107.png"))
    assert weekly.kind == "weekly_notice"
    assert weekly.weekly_notice_dismiss == (.5, .84)
    assert not weekly.hub_buttons
    assert hub.kind == "hub"
    assert hub.find("竞技模式", exact=True) == pytest.approx((.5, .448125), abs=.01)


@pytest.mark.parametrize("change", ["partial", "suffix", "low_score", "off_center", "body_position"])
def test_weekly_title_must_be_complete_high_confidence_and_at_header(change):
    scene = recorded()
    title = scene.boxes[0]
    if change == "partial": title.text = "每周任务"
    elif change == "suffix": title.text = "你的每周任务已完成"
    elif change == "low_score": title.score = .89
    elif change == "off_center": title.x = .2
    else: title.y = .55
    assert not scene.weekly_notice_title
    assert scene.weekly_notice_dismiss is None
    assert scene.kind == "unknown"  # Quest prose cannot become a main-menu button.


@pytest.mark.parametrize("change", ["missing_reward", "missing_progress", "missing_body",
                                    "bad_progress", "misaligned", "low_score", "duplicate", "blocked_blank"])
def test_weekly_title_alone_cannot_grant_dismiss_without_three_columns(change):
    scene = recorded()
    if change == "missing_reward": scene.boxes.pop(1)
    elif change == "missing_progress": scene.boxes.pop(13)
    elif change == "missing_body": scene.boxes = [b for b in scene.boxes if not (.28 <= b.x <= .39 and .49 <= b.y < .60)]
    elif change == "bad_progress": scene.boxes[13].text = "0/0"
    elif change == "misaligned": scene.boxes[13].x = .29
    elif change == "low_score": scene.boxes[1].score = .84
    elif change == "duplicate": scene.boxes.append(box("1750", .35, .38))
    else: scene.boxes.append(box("领取", .5, .84))
    assert scene.kind == "weekly_notice"
    assert scene.weekly_notice_dismiss is None


def test_weekly_notice_precedes_background_reward_and_hub():
    scene = recorded()
    scene.boxes += [box("本轮游戏完成", .5, .14), box("传统对战", .5, .3),
                    box("酒馆战棋", .5, .4), box("竞技模式", .5, .45)]
    assert scene.kind == "weekly_notice"


@pytest.mark.parametrize("boxes", [
    [box("在传统对战的排", .5, .3), box("模式或酒馆战棋中", .5, .4)],
    [box("传统对战", .34, .3), box("酒馆战棋", .66, .4)],
    [box("传统对战", .5, .8), box("酒馆战棋", .5, .9)],
    [box("传统对战", .5, .4), box("酒馆战棋", .5, .3)],
    [box("传统对战", .5, .3), box("酒馆战棋", .5, .4, .84)],
    [box("传统对战", .5, .3), box("传统对战", .5, .32), box("酒馆战棋", .5, .4)],
])
def test_body_words_or_unconfirmed_button_geometry_are_not_hub(boxes):
    assert Scene(boxes).kind == "unknown"


def test_weekly_dismiss_preserves_reward_and_ticket_state_then_rechecks_next_frame(controller, monkeypatch):
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = [(.32, .5)]
    controller.entries = 8
    controller.entry_pending = True
    controller.save()
    persisted = controller.path.read_bytes()
    monkeypatch.setattr(controller, "reconcile_ticket_task", lambda scene: pytest.fail("Notification must not reconcile entry"))
    assert controller.tick(recorded(), completed_arena())
    assert controller.engine.driver.clicks == [(.5, .84)]
    assert controller.path.read_bytes() == persisted
    assert controller.entries == 8 and controller.entry_pending
    assert controller.reward_opened and controller.reward_revealed == [(.32, .5)]
    assert controller.engine.reads == []  # Return to engine; no stale-frame follow-up click.
    monkeypatch.setattr(controller, "reconcile_ticket_task", lambda scene: False)
    assert controller.tick(Scene([box("本轮游戏完成", .5, .2)]), completed_arena())
    assert controller.engine.driver.clicks == [(.5, .84), (.67, .5)]
    assert controller.weekly_notice_attempts == 0


def test_weekly_dismiss_is_bounded_to_two_inputs(controller):
    scene = recorded()
    for _ in range(2): assert controller.tick(scene, completed_arena())
    with pytest.raises(RuntimeError, match="2 次"):
        controller.tick(scene, completed_arena())
    assert controller.engine.driver.clicks == [(.5, .84)] * 2
    assert controller.entries == 0


def test_unverified_weekly_layout_stops_without_click(controller):
    with pytest.raises(RuntimeError, match="三列布局"):
        controller.tick(Scene([box("你的每周任务", .5, .22)]), completed_arena())
    assert controller.engine.driver.clicks == []


@pytest.mark.parametrize("exc", [KeyboardInterrupt("F8 stop"), RuntimeError("input failed")])
def test_weekly_dismiss_propagates_stop_and_input_errors(controller, monkeypatch, exc):
    def fail(point): raise exc
    monkeypatch.setattr(controller.engine.driver, "click", fail)
    with pytest.raises(type(exc)) as caught:
        controller.tick(recorded(), completed_arena())
    assert caught.value is exc
    assert controller.weekly_notice_attempts == 1
    assert controller.engine.driver.moves == []


def test_real_hub_still_opens_only_arena(controller):
    assert controller.tick(recorded("hub-20261107"), None)
    assert controller.engine.driver.clicks == [(.5, .448125)]
    assert controller.entries == 0
