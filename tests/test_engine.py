from dataclasses import dataclass
import json
from pathlib import Path
import time
from types import SimpleNamespace
import pytest
from lushi.config import Config
from lushi.engine import CardNotRecognized, Engine
from lushi.state import GameState, Choice, Option
from lushi.cards import Cards
from lushi.state import Entity
from lushi.vision import Scene, TextBox


@dataclass
class Action:
    kind: str = "end_turn"
    reason: str = "结束回合"
    source: int = 0
    target: int = 0
    sub_index: int = -1


class FakeDriver:
    def __init__(self):
        self.clicks = []

    def click(self, point, right=False):
        self.clicks.append((point, right))


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    e = Engine(Config(install_dir=str(tmp_path), mode="casual"))
    e.session_file = tmp_path / "session-test.jsonl"
    e.events = []
    e.emit_callback = e.events.append
    e.driver = FakeDriver()
    e.pause = lambda seconds: None
    e.read_scene = lambda save=False: Scene([TextBox("结束回合", .99, .8, .45)])
    e.policy = SimpleNamespace(choose=lambda state: Action())
    e.executed = []
    e.execute = lambda state, action: e.executed.append(action)
    return e


def state(my_turn=True):
    s = GameState()
    s.created = True
    s.local_id = 1
    s.players = {1: 2, 2: 3}
    s.game_type = "GT_CASUAL"
    s.format_type = "FT_WILD"
    s.entity(2).tags["CURRENT_PLAYER"] = str(int(my_turn))
    s.game.tags["TURN"] = "4"
    s.options_valid = True
    s.options_at = time.monotonic()-1
    s.options_version = 3
    return s


def test_ticket_goal_continues_past_ordinary_time_limit(engine):
    engine.started = time.monotonic() - 4000
    engine.config.max_minutes = 60
    assert engine.time_limit_reached()
    engine.config.mode = "arena"
    engine.config.arena_ticket_goal = 10
    engine.config.arena_task_id = "ten-tickets"
    assert not engine.time_limit_reached()
    engine.stop()
    assert engine.stop_event.is_set()


def test_ticket_progress_in_snapshot(engine):
    progress = dict(task_id="ten-tickets", target=10, confirmed=3, pending=True, completed=False)
    engine.arena = SimpleNamespace(goal_active=True, ticket_progress=lambda: progress)
    assert engine.snapshot()["arena_tickets"] == progress


def test_next_match_does_not_inherit_midgame_resume_flag(engine):
    engine.active_game_key = (engine.follower.generation, 1)
    engine.joined_in_progress = True
    s = state(my_turn=False)
    s.game_number = 2
    engine.game_tick(s)
    assert not engine.joined_in_progress


def pending(e, s, elapsed=8, retries=0):
    e.follower.parser.state = s
    e.follower.poll = lambda: None
    e.pending = dict(action=Action(), version=s.options_version,
                     at=time.monotonic()-elapsed, retries=retries,
                     game=s.game_number, generation=e.follower.generation, turn=s.turn,
                     sent_version=s.sent_action_version, confirmed=False)


def sent(s, source=0, target=0, kind="END_TURN", sub_index=-1, matched=True):
    s.sent_action_version += 1
    s.last_sent_action = dict(source=source, target=target, kind=kind,
                              sub_index=sub_index, matched=matched, options_id=s.options_id)


def titan_state():
    s = state()
    s.entity(10).name = "脱困古神尤格-萨隆"
    s.entity(10).tags.update(CONTROLLER="1", ZONE="PLAY", CARDTYPE="MINION")
    s.entity(20).name = "支配意志"
    s.entity(20).card_id = "YOG_516t"
    s.options = [Option(1, "POWER", 10, subs=[Option(2, "POWER", 20, targets=[30], has_targets=True)])]
    return s


def timeline_state():
    s = state()
    s.player_names = {1: "Local#1234", 2: "Opponent#5678"}
    s.choices[6] = Choice(6, "Local#1234", "GENERAL", 1, 1, [104, 105])
    for eid, card_id in ((104, "TIME_000ta"), (105, "TIME_000tb")):
        card = s.entity(eid)
        card.card_id = card_id
        card.tags.update(CONTROLLER="1", ZONE="SETASIDE")
    return s


def timeline_scene():
    return Scene([TextBox("时间线", .998, .2627, .6744),
                  TextBox("回溯", .92, .2054, .745), TextBox("维持", .999, .3171, .7438)])


@pytest.mark.parametrize("eid,index,expected", [(104, 0, (.3171, .7438)), (105, 1, (.2054, .745))])
def test_timeline_uses_named_buttons_not_discover_order(engine, eid, index, expected):
    s = timeline_state()
    engine.read_scene = timeline_scene
    engine.driver.move = lambda point: None
    engine.layout = SimpleNamespace(choice=lambda *args: pytest.fail("timeline must not use card slots"))
    action = SimpleNamespace(kind="choice", source=eid, choice_index=index)
    assert Engine.execute(engine, s, action)
    assert engine.driver.clicks == [(expected, False)]


def test_timeline_refines_actual_ocr_box_before_accepting_misread_rewind(engine):
    s = timeline_state()
    scene = timeline_scene()
    scene.boxes[1] = TextBox("回朔", .697, .2054, .745, .0345, .0325)
    engine.read_scene = lambda: scene
    engine.driver.move = lambda point: None
    engine.last_frame = object()
    calls = []
    def region(image, bounds, scale):
        assert image is engine.last_frame and scale == 3
        calls.append(bounds)
        return Scene([TextBox("回溯", .803, .20488, .74413)])
    engine.vision = SimpleNamespace(read_region=region)
    Engine.execute(engine, s, SimpleNamespace(kind="choice", source=105, choice_index=1))
    assert calls[0] == pytest.approx((.1778, .70275, .233, .78725))
    assert engine.driver.clicks == [((.20488, .74413), False)]


@pytest.mark.parametrize("change", ["opponent", "unknown_owner", "target", "wrong_card", "wrong_zone",
                                    "wrong_controller", "wrong_index", "done", "no_title", "no_keep",
                                    "low_title", "duplicate_button", "wrong_geometry", "bad_rewind_crop"])
def test_timeline_requires_local_log_and_complete_visible_control(engine, change):
    s = timeline_state()
    scene = timeline_scene()
    choice = s.choices[6]
    action = SimpleNamespace(kind="choice", source=105, choice_index=1)
    if change == "opponent": choice.player = "Opponent#5678"
    if change == "unknown_owner": choice.player = "UNKNOWN HUMAN PLAYER"
    if change == "target": choice.kind = "TARGET"
    if change == "wrong_card": s.entity(104).card_id = "TIME_018"
    if change == "wrong_zone": s.entity(104).tags["ZONE"] = "HAND"
    if change == "wrong_controller": s.entity(104).tags["CONTROLLER"] = "2"
    if change == "wrong_index": action.choice_index = 0
    if change == "done": choice.done = True
    if change == "no_title": scene.boxes.pop(0)
    if change == "no_keep": scene.boxes.pop()
    if change == "low_title": scene.boxes[0].score = .6
    if change == "duplicate_button": scene.boxes.append(scene.boxes[1])
    if change == "wrong_geometry": scene.boxes[0].x = .1
    if change == "bad_rewind_crop":
        scene.boxes[1] = TextBox("回朔", .697, .2054, .745, .0345, .0325)
        engine.last_frame = object()
        engine.vision = SimpleNamespace(read_region=lambda *a, **k: Scene([TextBox("回朔", .95, .2, .74)]))
    engine.read_scene = lambda: scene
    with pytest.raises(RuntimeError, match="已停止输入"):
        Engine.execute(engine, s, action)
    assert engine.driver.clicks == []


def test_regular_discover_still_uses_existing_card_slots(engine):
    s = timeline_state()
    s.entity(104).card_id, s.entity(105).card_id = "CS2_029", "CS2_024"
    engine.read_scene = lambda: pytest.fail("ordinary choices do not use timeline UI")
    engine.layout = SimpleNamespace(choice=lambda index, count: (index/count, .4))
    engine.driver.move = lambda point: None
    Engine.execute(engine, s, SimpleNamespace(kind="choice", source=105, choice_index=1))
    assert engine.driver.clicks == [((.5, .4), False)]


@pytest.mark.parametrize("animation_frames", [0, 2])
def test_timeline_waits_for_logged_receipt_without_generic_confirm_click(engine, animation_frames):
    from lushi.policy import Action as PolicyAction
    s = timeline_state()
    scene = timeline_scene()
    scene.boxes.append(TextBox("确认", .99, .7, .8))
    frames = iter([Scene([]) for _ in range(animation_frames)] + [scene])
    engine.read_scene = lambda: next(frames)
    engine.driver.move = lambda point: None
    engine.follower.poll = lambda: None
    engine.policy = SimpleNamespace(choose=lambda state: PolicyAction("choice", source=105, choice_index=1))
    engine.execute = lambda state, action: Engine.execute(engine, state, action)
    for _ in range(animation_frames):
        engine.do_choice(s, s.choices[6])
        assert not engine.driver.clicks and not engine.choice_attempts
    engine.do_choice(s, s.choices[6])
    assert engine.driver.clicks == [((.2054, .745), False)]
    assert not s.choices[6].done
    assert engine.choice_attempts[(engine.follower.generation, s.game_number, 6)] == 1


def test_titan_verifies_ability_title_then_targets(engine):
    s = titan_state()
    engine.layout = SimpleNamespace(entity=lambda state, eid: (eid/100, .5))
    engine.driver.move = lambda point: None
    engine.read_scene = lambda: Scene([TextBox("支配意志", .99, .42, .4)])
    assert Engine.execute(engine, s, Action("titan", source=10, target=30, sub_index=2)) is True
    assert engine.driver.clicks == [((.1, .5), False), ((.42, .4), False), ((.3, .5), False)]


def test_titan_unknown_panel_cancels_and_blocks_without_ability_click(engine):
    s = titan_state()
    engine.layout = SimpleNamespace(entity=lambda state, eid: (eid/100, .5))
    engine.read_scene = lambda: Scene([TextBox("其他技能", .99, .42, .4)])
    assert Engine.execute(engine, s, Action("titan", source=10, target=30, sub_index=2)) is False
    assert engine.driver.clicks == [((.1, .5), False), ((.91, .70), True)]
    assert (engine.follower.generation, s.game_number, s.turn, 10) in engine.blocked_sources
    assert any(event.get("outcome") == "ability-unrecognized" for event in engine.events)


@pytest.mark.parametrize("change", ["wrong_target", "used", "hand", "enemy", "missing_sub"])
def test_titan_rejects_stale_or_illegal_skill_before_input(engine, change):
    s = titan_state()
    if change == "wrong_target": s.options[0].subs[0].targets = [31]
    if change == "used": s.options[0].subs[0].error = "TITAN_ABILITY_ALREADY_USED"
    if change == "hand": s.entity(10).tags["ZONE"] = "HAND"
    if change == "enemy": s.entity(10).tags["CONTROLLER"] = "2"
    if change == "missing_sub": s.options[0].subs.clear()
    with pytest.raises(RuntimeError, match="合法选项"):
        Engine.execute(engine, s, Action("titan", source=10, target=30, sub_index=2))
    assert not engine.driver.clicks


def test_receipt_checks_main_option_even_when_source_target_and_sub_match(engine):
    s = state()
    pending(engine, s)
    action = Action(kind="play", source=70)
    action.option_index = 6
    engine.pending["action"] = action
    sent(s, source=70, kind="POWER")
    s.last_sent_action["index"] = 7
    with pytest.raises(RuntimeError, match="游戏执行与预期不符"):
        engine.verify_sent(s)
    s.last_sent_action["index"] = 6
    engine.verify_sent(s)
    assert engine.pending["confirmed"]


def test_casual_accepts_wild_protocol_format(engine):
    s = state()
    engine.follower.parser.state = s
    engine.follower.poll = lambda: None
    engine.game_tick(s)
    assert len(engine.executed) == 1
    assert engine.pending is not None


@pytest.mark.parametrize("mode,game_type,format_type", [
    ("casual", "GT_RANKED", "FT_STANDARD"),
    ("casual", "GT_ARENA", "FT_WILD"),
    ("standard", "GT_RANKED", "FT_WILD"),
    ("standard", "GT_CASUAL", "FT_STANDARD"),
])
def test_mode_mismatch_never_sends_input(engine, mode, game_type, format_type):
    s = state()
    engine.config.mode = mode
    s.game_type, s.format_type = game_type, format_type
    with pytest.raises(RuntimeError, match="模式不符"):
        engine.game_tick(s)
    assert engine.executed == [] and engine.driver.clicks == []


def test_missing_game_identity_or_opponent_turn_waits(engine):
    s = state(my_turn=False)
    engine.game_tick(s)
    assert engine.executed == []
    s.game_type = ""
    engine.game_tick(s)
    assert engine.executed == []
    assert engine.stats["phase"] == "载入战局"


def test_partial_options_packet_must_settle_before_action(engine):
    s = state()
    s.options_at = time.monotonic()
    engine.game_tick(s)
    assert engine.executed == []
    assert engine.stats["phase"] == "等待动画"


def test_pending_action_does_not_repeat_until_timeout(engine):
    s = state()
    pending(engine, s, elapsed=1)
    assert engine.check_pending(s) is False
    assert engine.executed == [] and engine.driver.clicks == []


def test_pending_action_retries_only_once_then_stops(engine):
    s = state()
    pending(engine, s)
    assert engine.check_pending(s) is False
    assert len(engine.executed) == 1
    assert engine.pending["retries"] == 1
    engine.pending["at"] = time.monotonic()-8
    with pytest.raises(RuntimeError, match="重试"):
        engine.check_pending(s)
    assert len(engine.executed) == 1


def test_accepted_retry_waits_for_long_animation_without_reclick(engine):
    s = state()
    s.options_valid = False
    pending(engine, s, elapsed=8, retries=1)
    assert engine.check_pending(s) is False
    assert engine.executed == [] and engine.driver.clicks == []
    engine.pending["at"] = time.monotonic()-31
    with pytest.raises(RuntimeError):
        engine.check_pending(s)


def test_new_option_packet_without_send_discards_pending_without_success(engine):
    s = state()
    pending(engine, s)
    s.options_version += 1
    assert engine.check_pending(s) is True
    assert engine.pending is None and engine.executed == []
    assert any(event.get("outcome") == "not-confirmed" for event in engine.events)
    assert not any(event.get("message") == "游戏已确认动作" for event in engine.events)


def test_turn_timeout_without_send_discards_pending_without_retry(engine):
    s = state()
    pending(engine, s)
    s.game.tags["TURN"] = "5"
    s.entity(2).tags["CURRENT_PLAYER"] = "0"
    assert engine.check_pending(s) is True
    assert engine.pending is None and engine.executed == []
    assert any(event.get("outcome") == "not-confirmed" for event in engine.events)


def test_choice_update_without_send_can_be_replanned(engine):
    s = state()
    pending(engine, s)
    s.player_names[1] = "Local#1234"
    s.choices[2] = Choice(2, "Local#1234", "GENERAL", entities=[10])
    assert engine.check_pending(s) is True
    assert engine.pending is None and engine.executed == []
    assert any(event.get("outcome") == "not-confirmed" for event in engine.events)


@pytest.mark.parametrize("source,target,matched", [(11, 20, True), (10, 21, True), (10, 20, False)])
def test_actual_wrong_source_target_or_unmapped_receipt_stops(engine, source, target, matched):
    s = state()
    pending(engine, s)
    engine.pending["action"] = Action(kind="attack", source=10, target=20)
    sent(s, source=source, target=target, kind="POWER", matched=matched)
    with pytest.raises(RuntimeError, match="执行与预期不符"):
        engine.verify_sent(s)
    assert not engine.pending["confirmed"] and engine.executed == []


def test_end_turn_receipt_must_have_end_turn_kind(engine):
    s = state()
    pending(engine, s)
    sent(s, source=0, target=0, kind="POWER")
    with pytest.raises(RuntimeError):
        engine.verify_sent(s)


def test_choose_one_receipt_must_match_suboption(engine):
    s = state()
    pending(engine, s)
    engine.pending["action"] = Action(kind="play", source=10, sub_index=1)
    sent(s, source=10, kind="POWER", sub_index=0)
    with pytest.raises(RuntimeError):
        engine.verify_sent(s)


def test_correct_receipt_waits_for_animation_and_confirms_only_once(engine):
    s = state()
    pending(engine, s)
    sent(s)
    s.options_valid = False
    assert engine.check_pending(s) is False
    assert engine.pending["confirmed"]
    assert engine.executed == [] and engine.driver.clicks == []
    s.options_version += 1
    assert engine.check_pending(s) is True
    assert engine.pending is None
    assert sum(event.get("message") == "游戏已确认动作" for event in engine.events) == 1
    assert not any(event.get("outcome") == "not-confirmed" for event in engine.events)


def test_old_receipt_before_action_is_not_confirmation(engine):
    s = state()
    sent(s)
    pending(engine, s)
    engine.verify_sent(s)
    assert engine.pending["confirmed"] is False


def test_wrong_play_is_detected_before_discover_is_clicked(engine):
    s = state()
    engine.active_game_key = (engine.follower.generation, s.game_number)
    pending(engine, s)
    engine.pending["action"] = Action(kind="play", source=10)
    sent(s, source=11, kind="POWER")
    s.player_names[1] = "Local#1234"
    s.choices[2] = Choice(2, "Local#1234", "GENERAL", entities=[99])
    choices = []
    engine.do_choice = lambda state, choice: choices.append(choice)
    with pytest.raises(RuntimeError, match="执行与预期不符"):
        engine.game_tick(s)
    assert choices == [] and engine.executed == []


def test_game_completion_counted_once_and_stops_on_decks(engine, tmp_path):
    s = state()
    s.entity(2).tags["PLAYSTATE"] = "WON"
    s.game.tags["STATE"] = "COMPLETE"
    engine.read_scene = lambda save=False: Scene([
        TextBox("选择套牌", .99, .4, .15), TextBox("我的收藏", .99, .4, .9)])
    engine.menu_tick(s)
    engine.menu_tick(s)
    assert engine.stats["games"] == 1 and engine.stats["wins"] == 1
    assert engine.stop_event.is_set()
    records = (tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(records) == 1 and json.loads(records[0])["result"] == "WON"


@pytest.mark.parametrize("has_draft", [False, True])
def test_arena_history_records_drafted_ids_instead_of_constructed_deck(engine, tmp_path, has_draft):
    engine.config.mode = "arena"
    engine.config.deck_name = "快攻瞎"
    drafted = ["TTN_039", "TTN_039", "BE_566"]
    if has_draft:
        engine.arena = SimpleNamespace(data={"deck": drafted, "hero_class": "DEMONHUNTER"},
                                       tick=lambda scene, state: True)
    s = state()
    s.game_type = "GT_ARENA"
    s.game.tags["STATE"] = "COMPLETE"
    s.entity(2).tags["PLAYSTATE"] = "LOST"
    engine.read_scene = lambda save=False: Scene([TextBox("寻找对手", .99, .5, .4)])
    engine.menu_tick(s)
    record = json.loads((tmp_path / "history.jsonl").read_text(encoding="utf-8"))
    assert record["mode"] == "arena" and record["deck"] == "竞技场自动选牌"
    assert record["hero_class"] == ("DEMONHUNTER" if has_draft else "")
    assert record["arena_deck"] == (drafted if has_draft else [])
    assert record["result"] == "LOST"
    emitted = next(event for event in engine.events if event["event"] == "stats")
    drafted.clear()
    assert emitted["arena_deck"] == record["arena_deck"]


@pytest.mark.parametrize("mode", ["casual", "standard"])
def test_constructed_history_keeps_configured_deck_without_arena_fields(engine, tmp_path, mode):
    engine.config.mode = mode
    engine.config.deck_name = "自定义标准套牌"
    s = state()
    s.game.tags["STATE"] = "COMPLETE"
    s.entity(2).tags["PLAYSTATE"] = "WON"
    engine.read_scene = lambda save=False: Scene([TextBox("寻找对手", .99, .5, .4)])
    engine.menu_tick(s)
    record = json.loads((tmp_path / "history.jsonl").read_text(encoding="utf-8"))
    assert record["deck"] == "自定义标准套牌"
    assert "arena_deck" not in record and "hero_class" not in record


def test_stale_completed_log_does_not_dismiss_matching_screen(engine):
    s = state()
    s.game.tags["STATE"] = "COMPLETE"
    engine.completed.add((engine.follower.generation, s.game_number))
    engine.read_scene = lambda save=False: Scene([TextBox("寻找对手", .99, .5, .4)])
    engine.menu_tick(s)
    assert engine.driver.clicks == []
    assert engine.awaiting_match
    assert engine.stats["phase"] == "匹配中"


def mac_landing():
    return Scene([TextBox("抵制不良游戏", .99, .37, .46), TextBox("注意自我保护", .99, .37, .52),
                  TextBox("点击开始", .99, .5, .81)])


def mac_hub():
    return Scene([TextBox("传统对战活动", .99, .2, .15), TextBox("传统对战", .66, .51, .35),
                  TextBox("传统对战", .99, .5, .34), TextBox("酒馆战棋", .99, .5, .44)])


def mac_arena_hub():
    hub = mac_hub()
    hub.boxes.append(TextBox("竞技模式", .99, .5, .54))
    return hub


def mac_arena_ready():
    return Scene([TextBox("竞技模式", .99, .407, .026), TextBox("最佳奖励", .99, .414, .327),
                  TextBox("28张通票", .99, .747, .464), TextBox("查看套牌", .99, .519, .874),
                  TextBox("开始", .99, .753, .765)])


def mac_arena_entry():
    return Scene([TextBox("最佳奖励", .99, .75, .24), TextBox("31张通票", .99, .78, .84),
                  TextBox("使用通票", .99, .78, .9)])


def mac_card_update():
    return Scene([TextBox("以下卡牌有所变动", .99, .5, .25), TextBox("确定", .99, .51, .83)])


def mac_card_ban():
    return Scene([TextBox("卡牌禁用提示", .99, .5, .58), TextBox("这张牌已在竞技模式中被禁用", .99, .5, .64),
                  TextBox("关闭", .99, .5, .73)])


def mac_weekly():
    recorded = Path(__file__).parent / "fixtures/weekly-popup-20261116.json"
    return Scene([TextBox(**box) for box in json.loads(recorded.read_text(encoding="utf-8"))["boxes"]])


@pytest.fixture
def mac_probe(engine):
    engine.config.backend = "macos"
    engine.follower.poll = lambda: None
    engine.driver.activate = lambda: None
    engine.driver.foreground = lambda: True
    return engine


@pytest.mark.parametrize("destination", [mac_arena_ready, mac_arena_entry])
def test_mac_click_test_stops_before_matching_or_spending_a_ticket(mac_probe, monkeypatch, destination):
    e = mac_probe
    e.config.mode = "arena"
    e.config.arena_entries = 1
    e.config.validate = lambda: None
    driver = e.driver
    frames = iter([mac_arena_hub(), Scene([]), destination()])
    e.read_scene = lambda: next(frames)
    e.menu_tick = lambda *_: pytest.fail("点击测试不能进入自动导航")
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: SimpleNamespace(
        refresh_if_needed=lambda: None, require_valid=lambda: None))
    monkeypatch.setattr("lushi.engine.mac_log_setup_issue", lambda *_: "")
    monkeypatch.setattr("lushi.mac_driver.MacDriver", lambda *args, **kwargs: driver)
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    monkeypatch.setattr("lushi.arena.ArenaController", lambda *_: pytest.fail("点击测试不能启动竞技场控制器"))
    e.run(click_test=True)
    assert driver.clicks == [((.5, .54), False)]
    assert e.stats["actions"] == 1 and not e.awaiting_match
    assert e.stats["phase"] == "已完成" and "竞技模式" in e.stats["message"]
    assert e.events[-1]["event"] == "finished"


@pytest.mark.parametrize("before,after,point,label", [
    (mac_landing, mac_card_update, (.5, .81), "点击开始"),
    (mac_card_update, mac_card_ban, (.51, .83), "卡牌变动通知"),
    (mac_card_ban, mac_weekly, (.5, .73), "卡牌禁用提示"),
    (mac_weekly, mac_arena_hub, (.5, .84), "每周任务通知"),
])
def test_mac_click_test_confirms_transition_without_dismissing_next_notice(mac_probe, before, after, point, label):
    frames = iter([before(), after()])
    mac_probe.read_scene = lambda: next(frames)
    mac_probe._test_mac_click()
    assert mac_probe.driver.clicks == [(point, False)]
    assert mac_probe.stats["phase"] == "已完成" and label in mac_probe.stats["message"]


@pytest.mark.parametrize("scene", [Scene([]), mac_hub(), mac_arena_entry(), mac_arena_ready(),
                                    Scene([TextBox("正在匹配", .99, .5, .4)]),
                                    Scene([TextBox("点击开始", .99, .5, .81)])])
def test_mac_click_test_refuses_non_entry_screens(mac_probe, scene):
    mac_probe.read_scene = lambda: scene
    with pytest.raises(RuntimeError, match="未点击"):
        mac_probe._test_mac_click()
    assert not mac_probe.driver.clicks


@pytest.mark.parametrize("change", ["duplicate", "outside", "low-score", "unrelated"])
def test_mac_click_test_requires_one_verified_arena_button(mac_probe, change):
    scene = mac_arena_hub()
    if change == "duplicate": scene.boxes.append(TextBox("竞技场", .98, .51, .55))
    if change == "outside": scene.boxes[-1].x = .9
    if change == "low-score": scene.boxes[-1].score = .82
    if change == "unrelated": scene.boxes[-1].text = "竞技模式活动"
    mac_probe.read_scene = lambda: scene
    with pytest.raises(RuntimeError, match="未点击"):
        mac_probe._test_mac_click()
    assert not mac_probe.driver.clicks


@pytest.mark.parametrize("game_starts", ["before", "while-reading"])
def test_mac_click_test_checks_for_live_game_again_before_click(mac_probe, game_starts):
    polls = iter([state()] if game_starts == "before" else [GameState(), state()])
    mac_probe.follower.poll = lambda: setattr(mac_probe.follower.parser, "state", next(polls))
    mac_probe.read_scene = mac_arena_hub
    with pytest.raises(RuntimeError, match="未结束的对局"):
        mac_probe._test_mac_click()
    assert not mac_probe.driver.clicks


def test_mac_click_test_does_not_retry_an_unchanged_page(mac_probe):
    mac_probe.read_scene = mac_arena_hub
    with pytest.raises(RuntimeError, match="未确认页面跳转"):
        mac_probe._test_mac_click()
    assert mac_probe.driver.clicks == [((.5, .54), False)]
    assert mac_probe.stats["phase"] != "已完成"


@pytest.mark.parametrize("notice", [mac_card_update, mac_card_ban])
@pytest.mark.parametrize("change", ["extra-control", "wrong-text", "low-score", "off-center", "missing-context",
                                    "duplicate-title", "unreadable-title"])
def test_mac_notices_never_grant_ambiguous_clicks_or_background_navigation(mac_probe, notice, change):
    scene = notice()
    if change == "duplicate-title": scene.boxes.append(scene.boxes[0])
    if change == "unreadable-title": scene.boxes[0].score = .8
    if change == "extra-control": scene.boxes.append(TextBox("购买", .99, .34, scene.boxes[-1].y))
    if change == "wrong-text": scene.boxes[-1].text = "确认购买"
    if change == "low-score": scene.boxes[-1].score = .89
    if change == "off-center": scene.boxes[-1].x = .61
    if change == "missing-context": scene.boxes[-2].x = .23
    scene.boxes.extend(mac_arena_hub().boxes)
    mac_probe.read_scene = lambda **_: scene
    with pytest.raises(RuntimeError, match="未点击"):
        mac_probe._test_mac_click()
    mac_probe.menu_tick(GameState())
    assert not mac_probe.driver.clicks


def test_mac_game_menu_blocks_arena_controls_underneath(mac_probe):
    from lushi.driver import InputPaused
    scene = mac_arena_ready()
    scene.boxes.append(TextBox("游戏菜单", .99, .5, .27))
    mac_probe.vision = SimpleNamespace(read=lambda _: scene)
    with pytest.raises(InputPaused, match="游戏菜单"):
        mac_probe.recognize_scene(None)
    assert not mac_probe.driver.clicks


def test_mac_practice_deck_selection_never_starts_constructed(mac_probe):
    scene = Scene([TextBox("选择套牌", .99, .47, .1), TextBox("练习模式", .99, .41, .04),
                   TextBox("开始", .99, .75, .8)])
    mac_probe.read_scene = lambda **_: scene
    with pytest.raises(RuntimeError, match="练习模式"):
        mac_probe.menu_tick(GameState())
    assert not mac_probe.driver.clicks


@pytest.mark.parametrize("mode", ["arena", "casual"])
def test_mac_startup_notices_take_priority_over_game_navigation(mac_probe, mode):
    mac_probe.config.mode = mode
    if mode == "arena":
        mac_probe.arena = SimpleNamespace(tick=lambda *_: pytest.fail("弹窗尚未关闭，不能进入竞技场"))
    frames = iter([mac_card_update(), mac_card_ban()])
    mac_probe.read_scene = lambda **_: next(frames)
    mac_probe.menu_tick(GameState())
    mac_probe.menu_tick(GameState())
    assert mac_probe.driver.clicks == [((.51, .83), False), ((.5, .73), False)]


@pytest.mark.parametrize("mode", ["casual", "standard", "wild"])
def test_mac_constructed_entry_uses_verified_controls_and_limits_each_page(engine, mode):
    engine.config.backend, engine.config.mode = "macos", mode
    s = GameState()
    for scene, label, point in [(mac_landing(), "点击开始", (.5, .81)), (mac_hub(), "传统对战", (.5, .34))]:
        engine.read_scene = lambda save=False: scene
        engine.driver.clicks.clear()
        for _ in range(3):
            engine.menu_tick(s)
        with pytest.raises(RuntimeError, match=label):
            engine.menu_tick(s)
        assert engine.driver.clicks == [(point, False)] * 3


@pytest.mark.parametrize("change", ["missing", "duplicate", "outside", "low-score", "unrelated", "no-notice"])
def test_mac_landing_does_not_fall_through_to_stale_result(engine, change):
    engine.config.backend = "macos"
    scene = mac_landing()
    if change == "missing": scene.boxes.pop()
    if change == "duplicate": scene.boxes.append(scene.boxes[-1])
    if change == "outside": scene.boxes[-1].x = .88
    if change == "low-score": scene.boxes[-1].score = .65
    if change == "unrelated": scene.boxes[-1].text = "点击开始购买"
    if change == "no-notice": scene.boxes = scene.boxes[-1:]
    engine.read_scene = lambda save=False: scene
    s = GameState()
    s.game.tags["STATE"] = "COMPLETE"
    engine.completed.add(engine.completion_key(s))
    engine.menu_tick(s)
    assert not engine.driver.clicks and engine.navigation_tries == 0
    assert engine.stats["phase"] == "等待炉石界面"


@pytest.mark.parametrize("scene", [mac_landing(), mac_hub()])
def test_mac_entry_keeps_retry_limit_across_blank_frames(engine, scene):
    engine.config.backend = "macos"
    frames = iter([scene, Scene([])] * 3 + [scene])
    engine.read_scene = lambda save=False: next(frames)
    s = GameState()
    for _ in range(6):
        engine.menu_tick(s)
    with pytest.raises(RuntimeError, match="3 次"):
        engine.menu_tick(s)
    assert len(engine.driver.clicks) == 3


@pytest.mark.parametrize("scene", [mac_landing(), mac_hub()])
def test_mac_entry_propagates_focus_loss_and_stops_at_goal(engine, scene):
    from lushi.driver import InputPaused
    engine.config.backend = "macos"
    engine.read_scene = lambda save=False: scene
    def lose_focus(point):
        raise InputPaused("炉石不在前台")
    engine.driver.click = lose_focus
    with pytest.raises(InputPaused, match="前台"):
        engine.menu_tick(GameState())
    assert engine.navigation_tries == 0
    engine.stats["games"] = engine.config.max_games
    engine.menu_tick(GameState())
    assert engine.stop_event.is_set()


def test_mode_selection_clicks_shield_above_caption(engine):
    s = GameState()
    engine.read_scene = lambda save=False: Scene([
        TextBox("休闲模式", .99, .73, .58), TextBox("标准模式", .99, .27, .58)])
    engine.menu_tick(s)
    (point, right), = engine.driver.clicks
    assert point == pytest.approx((.73, .36))
    assert right is False


def test_wild_menu_and_rank_guard_only_accept_wild(engine):
    engine.config.mode = "wild"
    engine.read_scene = lambda save=False: Scene([
        TextBox("狂野模式", .99, .49, .58), TextBox("标准模式", .99, .27, .58)])
    engine.menu_tick(GameState())
    assert engine.driver.clicks[0][0] == pytest.approx((.49, .36))
    s = state(my_turn=False)
    s.game_type = "GT_RANKED"
    s.format_type = ""
    engine.game_tick(s)
    s.format_type = "FT_WILD"
    engine.game_tick(s)
    s.format_type = "FT_STANDARD"
    with pytest.raises(RuntimeError, match="模式不符"):
        engine.game_tick(s)
    assert not engine.executed


def test_named_wild_queue_filters_same_name_in_standard(engine, monkeypatch):
    from lushi.strategy_library import CTA_PALADIN, PURE_PALADIN
    engine.config.mode, engine.config.deck_name = "wild", "骑士"
    saved = [dict(name="骑士", code=PURE_PALADIN.code, format=2), dict(name="骑士", code=CTA_PALADIN.code, format=1)]
    monkeypatch.setattr("lushi.engine.decks", lambda _: saved)
    engine.read_scene = lambda save=False: Scene([TextBox("选择套牌", .99, .5, .15), TextBox("狂野模式", .99, .7, .05),
                                                  TextBox("骑士", .99, .75, .6), TextBox("开始", .99, .75, .85)])
    engine.menu_tick(GameState())
    assert engine.queued_deck == (engine.follower.generation, CTA_PALADIN.code)
    assert len(engine.driver.clicks) == 1
    saved.append(dict(name="骑士", code=CTA_PALADIN.code, format=1))
    with pytest.raises(RuntimeError, match="同名"):
        engine.menu_tick(GameState())
    assert len(engine.driver.clicks) == 1


def test_internal_completion_stop_keeps_completed_status(tmp_path, monkeypatch):
    from lushi.driver import EmergencyStop
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: SimpleNamespace(
        require_valid=lambda: {}, refresh_if_needed=lambda: {}))

    class LoopDriver:
        def __init__(self, stop_event, install_dir, *, read_only=False):
            self.stop_event = stop_event

        def stopped(self):
            if self.stop_event.is_set():
                raise EmergencyStop("停止指令")

        def foreground(self): return True
        def activate(self): pass
        def click(self, point, right=False): pass

    class FakeCards:
        def __len__(self): return 1
        def enrich(self, state): return state

    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    monkeypatch.setattr("lushi.engine.WindowsDriver", LoopDriver)
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    monkeypatch.setattr("lushi.cards.Cards", FakeCards)
    monkeypatch.setattr("lushi.policy.Policy", lambda cards, strategy: None)
    events, pauses = [], []
    config = Config(backend="windows")
    config.validate = lambda: None
    e = Engine(config, emit=events.append)
    e.follower = SimpleNamespace(poll=lambda: None, parser=SimpleNamespace(state=GameState()), generation=1)

    def pause(seconds):
        pauses.append(seconds)
        if e.stop_event.is_set():
            raise EmergencyStop("停止指令")

    def complete(state):
        e.status("已完成", "已返回套牌页")
        e.stop_event.set()

    e.pause = pause
    e.menu_tick = complete
    e.run()
    finished = [event for event in events if event.get("event") == "finished"]
    assert len(finished) == 1 and finished[0]["phase"] == "已完成"
    assert .35 not in pauses
    assert not any(event.get("phase") == "已停止" for event in events)


PORTAL_RULES = "为你的对手召唤一个1/1的恶魔。当它死亡时，抽一张牌，并将下一道传送门洗入你的牌库。"


def hover_fixture(engine, other_rules="抽一张牌。"):
    engine.cards = Cards(data=[
        {"id": "portal", "text": PORTAL_RULES}, {"id": "other", "text": other_rules},
        {"id": "short", "text": "造成3点伤害。"},
    ])
    wanted = Entity(30, "portal", "第一道阿古斯传送门")
    return wanted, [wanted, Entity(31, "other", "其他手牌")]


def hover_scene(lines, x=.55, y=.72, height=.016, width=.15):
    return Scene([TextBox(line, .98, x, y + i*.026, width, height) for i, line in enumerate(lines)])


def test_hover_rules_accepts_the_real_clipped_portal_ocr(engine):
    wanted, hand = hover_fixture(engine)
    # Actual session-20261106-021548 OCR: two clipped Chinese characters and no title.
    scene = hover_scene(["为你的对手召唤一", "个1/1的恶魔。当它死亡", "时，抽一张牌，并将下", "道传送门洗入你的牌库。"])
    assert engine.verify_hover_rules(scene, wanted, hand)
    assert engine.driver.clicks == []


def test_hover_rules_rejects_a_nearly_identical_other_hand_card(engine):
    wanted, hand = hover_fixture(engine, PORTAL_RULES.replace("1/1", "2/1"))
    assert not engine.verify_hover_rules(hover_scene([PORTAL_RULES], height=.09), wanted, hand)


def test_hover_rules_rejects_short_target_rules(engine):
    wanted, hand = hover_fixture(engine)
    wanted.card_id = "short"
    assert not engine.verify_hover_rules(hover_scene(["造成3点伤害。"], height=.09), wanted, hand)


@pytest.mark.parametrize("changes", [{"height": .006}, {"y": .90}, {"width": 0}])
def test_hover_rules_rejects_non_enlarged_or_unmeasured_card_text(engine, changes):
    wanted, hand = hover_fixture(engine)
    scene = hover_scene([PORTAL_RULES[:20], PORTAL_RULES[20:]], **changes)
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_hover_rules_cannot_join_effects_from_two_separate_cards(engine):
    wanted, hand = hover_fixture(engine)
    left = hover_scene([PORTAL_RULES[:12], PORTAL_RULES[12:24]], x=.32, y=.66)
    right = hover_scene([PORTAL_RULES[24:36], PORTAL_RULES[36:]], x=.68, y=.72)
    assert not engine.verify_hover_rules(Scene(left.boxes + right.boxes), wanted, hand)


def test_hover_rules_rejects_low_confidence_long_text(engine):
    wanted, hand = hover_fixture(engine)
    scene = hover_scene([PORTAL_RULES], height=.09)
    scene.boxes[0].score = .5
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_hover_rules_requires_known_card_and_does_not_confuse_identical_copies(engine):
    wanted, hand = hover_fixture(engine)
    hand.append(Entity(32, "portal", wanted.name))
    scene = hover_scene([PORTAL_RULES], height=.09)
    assert engine.verify_hover_rules(scene, wanted, hand)
    wanted.card_id = "unknown"
    assert not engine.verify_hover_rules(scene, wanted, hand)


AMBER_RULES = "战吼：如果你的手牌中有龙牌，则造成3点伤害。"


def amber_fixture(engine, other_name="其他手牌", other_rules="抽一张牌。"):
    engine.cards = Cards(data=[{"id": "amber", "text": AMBER_RULES},
                              {"id": "other", "text": other_rules}])
    wanted = Entity(30, "amber", "琥珀雏龙")
    # Actual title/effect OCR coordinates from the 03:09:12 error screenshot.
    scene = Scene([
        TextBox("琥珀维龙", .996, .515625, .74625, .06901, .05),
        TextBox("战吼：如果你的手牌", .995, .51953, .83125, .11718, .0325),
        TextBox("中有龙牌，则造成3点", .995, .51888, .860625, .12239, .02875),
        TextBox("伤害。", .998, .51529, .89, .03320, .0325),
    ])
    return wanted, [wanted, Entity(31, "other", other_name)], scene


def test_short_hover_rules_accept_real_amber_typo_with_independent_complete_effect(engine):
    wanted, hand, scene = amber_fixture(engine)
    assert engine.verify_hover_rules(scene, wanted, hand)
    assert engine.driver.clicks == []


def test_short_hover_rules_without_approximate_title_are_insufficient(engine):
    wanted, hand, scene = amber_fixture(engine)
    scene.boxes.pop(0)
    assert not engine.verify_hover_rules(scene, wanted, hand)


@pytest.mark.parametrize("change", [
    {"height": .01}, {"score": .5}, {"x": .30}, {"y": .89}, {"y": .60},
])
def test_short_hover_title_must_be_large_confident_and_in_same_card_group(engine, change):
    wanted, hand, scene = amber_fixture(engine)
    for name, value in change.items():
        setattr(scene.boxes[0], name, value)
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_short_hover_title_ambiguous_with_another_hand_name_is_rejected(engine):
    wanted, hand, scene = amber_fixture(engine, other_name="琥珀幼龙")
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_short_hover_rules_still_reject_identical_other_card_effect(engine):
    wanted, hand, scene = amber_fixture(engine, other_rules=AMBER_RULES)
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_short_hover_rules_need_the_short_final_ocr_line_for_full_coverage(engine):
    wanted, hand, scene = amber_fixture(engine)
    scene.boxes.pop()
    assert not engine.verify_hover_rules(scene, wanted, hand)


def test_short_hover_title_does_not_override_larger_other_hand_title(engine):
    wanted, hand, scene = amber_fixture(engine)
    scene.boxes.append(TextBox("其他手牌", .99, .7, .7, .15, .08))
    assert not engine.verify_hover_rules(scene, wanted, hand)


def real_executor(engine, s):
    engine.follower.parser.state = s
    engine.follower.poll = lambda: None
    engine.execute = Engine.execute.__get__(engine)
    engine.driver.move = lambda point: None
    engine.layout = SimpleNamespace(anchor=lambda name: (.8, .45) if name == "end_turn" else (.5, .5),
                                    entity=lambda state, eid: (.5, .95))
    for eid in (10, 11):
        s.entity(eid).name = str(eid)
        s.entity(eid).tags.update(CONTROLLER="1", ZONE="HAND", CARDTYPE="MINION", ZONE_POSITION=str(eid-9))
    if not s.options:
        s.options = [Option(0, "END_TURN"), Option(1, "POWER", 10), Option(2, "POWER", 11)]


def choose_first_playable(s):
    playable = next((o for o in s.options if o.entity_id and o.legal), None)
    return Action(kind="play", source=playable.entity_id) if playable else Action()


@pytest.mark.parametrize("backend, expected", [
    ("macos", (.847, .456)), ("windows", (.8, .45)), ("mumu", (.8, .45)),
])
def test_end_turn_tracks_visible_button_on_mac_only(engine, backend, expected):
    s = state()
    real_executor(engine, s)
    engine.config.backend = backend
    engine.read_scene = lambda save=False: Scene([TextBox("结束回合", .95, .847, .456)])
    engine.game_tick(s)
    assert engine.driver.clicks == [(expected, False)]


@pytest.mark.parametrize("boxes", [
    [], [TextBox("结束回合", .64, .845, .45)], [TextBox("结束回合", .97, .5, .45)],
    [TextBox("结束回合", .97, .845, .45), TextBox("结束回合", .93, .81, .44)],
    [TextBox("结束回合", .97, .845, .45), TextBox("游戏菜单", .93, .50, .30)],
])
def test_mac_end_turn_never_falls_back_to_anchor(engine, boxes):
    s = state()
    real_executor(engine, s)
    engine.config.backend = "macos"
    engine.read_scene = lambda save=False: Scene(boxes)
    with pytest.raises(RuntimeError, match="结束回合按钮"):
        engine.execute(s, Action())
    assert not engine.driver.clicks


def test_mac_end_turn_revalidates_turn_after_reading_control(engine):
    s = state()
    real_executor(engine, s)
    engine.config.backend = "macos"
    def switch_player(save=False):
        s.entity(2).tags["CURRENT_PLAYER"] = "0"
        return Scene([TextBox("结束回合", .95, .847, .456)])
    engine.read_scene = switch_player
    assert engine.execute(s, Action()) is False
    assert not engine.driver.clicks


def test_mac_end_turn_retry_uses_fresh_position_after_cancelling(engine):
    s = state()
    real_executor(engine, s)
    engine.config.backend = "macos"
    engine.game_tick(s)
    engine.pending["at"] -= 8
    frames = iter([Scene([TextBox("结束回合", .99, .8, .45)]),
                   Scene([TextBox("结束回合", .96, .847, .456)])])
    engine.read_scene = lambda save=False: next(frames)
    assert engine.check_pending(s) is False
    assert [pt for pt, right in engine.driver.clicks if not right] == [(.8, .45), (.847, .456)]
    assert engine.pending["retries"] == 1


def test_unrecognized_source_skips_without_click_or_pending_then_uses_other_option(engine):
    s = state()
    real_executor(engine, s)
    original = [Option(0, "END_TURN"), Option(1, "POWER", 10), Option(2, "POWER", 11)]
    s.options = original
    seen = []
    def choose(view):
        seen.append((view, [o.entity_id for o in view.options]))
        return choose_first_playable(view)
    engine.policy.choose = choose
    def locate(state, eid):
        if eid == 10: raise CardNotRecognized("unknown source")
        return (.4, .95)
    engine.locate_hand = locate
    engine.game_tick(s)
    assert engine.driver.clicks == [] and engine.stats["actions"] == 0
    assert engine.pending is None
    assert not any("action" in event for event in engine.events)
    engine.game_tick(s)
    assert [items for _, items in seen] == [[0, 10, 11], [0, 11]]
    assert seen[1][0] is not s and s.options is original and len(original) == 3
    assert engine.stats["actions"] == 1 and engine.pending["action"].source == 11
    assert len(engine.driver.clicks) == 2
    assert [r["action"]["source"] for r in engine.events if "action" in r] == [11]


def test_all_unrecognized_sources_can_end_turn_and_retry_next_turn(engine):
    s = state()
    real_executor(engine, s)
    s.options = [Option(0, "END_TURN"), Option(1, "POWER", 10)]
    engine.policy.choose = choose_first_playable
    attempts = []
    def locate(state, eid):
        attempts.append((state.turn, eid))
        raise CardNotRecognized("unknown source")
    engine.locate_hand = locate
    engine.game_tick(s)
    engine.game_tick(s)
    assert attempts == [(4, 10)]
    assert engine.pending["action"].kind == "end_turn" and engine.stats["actions"] == 1
    engine.pending = None
    s.game.tags["TURN"] = "6"
    engine.game_tick(s)
    assert attempts == [(4, 10), (6, 10)]
    assert engine.pending is None and engine.stats["actions"] == 1
    assert all(key[2] == 6 for key in engine.blocked_sources)


def test_target_hand_recognition_failure_after_source_click_remains_fatal(engine):
    s = state()
    real_executor(engine, s)
    s.options[1].targets, s.options[1].has_targets = [11], True
    def locate(state, eid):
        if eid == 11: raise CardNotRecognized("unknown target")
        return (.4, .95)
    engine.locate_hand = locate
    with pytest.raises(CardNotRecognized, match="target"):
        engine.execute(s, Action(kind="play", source=10, target=11))
    assert len(engine.driver.clicks) == 2
    assert engine.blocked_sources == set()
    assert not any(event.get("outcome") == "source-unrecognized" for event in engine.events)


def test_ocr_backend_errors_are_not_misclassified_as_unrecognized_cards(engine):
    s = state()
    real_executor(engine, s)
    def locate(*args): raise RuntimeError("backend failed")
    engine.locate_hand = locate
    with pytest.raises(RuntimeError, match="backend failed"):
        engine.execute(s, Action(kind="play", source=10))
    assert not engine.blocked_sources and engine.driver.clicks == []


def test_retry_with_unrecognized_source_clears_pending_for_replanning(engine):
    s = state()
    real_executor(engine, s)
    pending(engine, s)
    engine.pending["action"] = Action(kind="play", source=10)
    def locate(*args): raise CardNotRecognized("unknown source")
    engine.locate_hand = locate
    assert engine.check_pending(s) is True
    assert engine.pending is None and engine.stats["actions"] == 0
    assert len(engine.driver.clicks) == 1 and engine.driver.clicks[0][1] is True
    assert any(event.get("outcome") == "not-confirmed" for event in engine.events)


def test_failed_hover_saves_each_candidate_before_moving_away(engine, tmp_path):
    from PIL import Image
    s = state()
    real_executor(engine, s)
    s.entity(11).tags["ZONE"] = "DECK"
    count = [0]
    def read(save=False):
        count[0] += 1
        engine.last_frame = Image.new("RGB", (4, 4), (count[0], 0, 0))
        return Scene([])
    engine.read_scene = read
    with pytest.raises(CardNotRecognized):
        engine.locate_hand(s, 10)
    saved = sorted(tmp_path.glob("session-test-game*-turn4-source-10-try*.png"))
    assert len(saved) == 6
    assert [Image.open(path).getpixel((0, 0))[0] for path in saved] == list(range(1, 7))
    assert count[0] == 7  # Final neutral screenshot must not replace the six previews.


def recovered_hover_fixture(engine, title="威严的阿努比萨斯", score=.93, other_name="其他手牌"):
    from PIL import Image
    s = state()
    real_executor(engine, s)
    wanted = s.entity(10)
    wanted.name, wanted.card_id = "威严的阿努比萨斯", "anubisath"
    s.entity(11).name, s.entity(11).card_id = other_name, "other"
    rules = "<b>嘲讽</b>\n无法攻击。"
    engine.cards = Cards(data=[{"id": "anubisath", "text": rules}, {"id": "other", "text": "抽一张牌。"}])
    frame = Image.new("RGB", (4, 4))
    scene = hover_scene(["嘲讽", "无法攻击。"], y=.82, height=.03)
    engine.last_frame = frame
    engine.read_scene = lambda save=False: scene
    calls = []
    engine.hover_contexts = []
    def read(image, detected, original_rules, expected_title=None, expected_stats=None):
        calls.append((image, detected, original_rules))
        engine.hover_contexts.append((expected_title, expected_stats))
        return Scene([TextBox(title, score, .5, .74, .13, .055)] if title else [])
    engine.vision = SimpleNamespace(read_hover_title=read)
    return s, scene, frame, rules, calls


def test_locate_hand_recovers_title_using_original_rules_and_same_preview(engine):
    s, scene, frame, rules, calls = recovered_hover_fixture(engine)
    assert engine.locate_hand(s, 10) == (.5, .95)
    assert calls == [(frame, scene, rules)]
    assert engine.driver.clicks == []
    assert any(event.get("title") == "威严的阿努比萨斯" for event in engine.events)


def test_locate_hand_normal_title_does_not_invoke_hover_fallback(engine):
    s, scene, _, _, calls = recovered_hover_fixture(engine)
    scene.boxes.append(TextBox("威严的阿努比萨斯", .99, .5, .74, .13, .055))
    assert engine.locate_hand(s, 10) == (.5, .95)
    assert calls == []


def test_hover_sampling_receives_live_stats_instead_of_catalog_or_global_mana(engine):
    s, _, _, _, _ = recovered_hover_fixture(engine)
    s.entity(10).tags.update(COST="3", ATK="8", HEALTH="9", DAMAGE="2")
    assert engine.locate_hand(s, 10) == (.5, .95)
    assert engine.hover_contexts == [("威严的阿努比萨斯", dict(cost=3, attack=8, health=7))]


@pytest.mark.parametrize("change", ["missing_cost", "missing_attack", "missing_health", "invalid_cost", "invalid_damage", "bool_attack", "spell"])
def test_hover_sampling_missing_or_invalid_minion_values_disable_extra_branch(engine, change):
    s, _, _, _, _ = recovered_hover_fixture(engine)
    tags = s.entity(10).tags
    tags.update(COST="4", ATK="7", HEALTH="7")
    if change.startswith("missing_"):
        tags.pop({"missing_cost": "COST", "missing_attack": "ATK", "missing_health": "HEALTH"}[change])
    if change == "invalid_cost": tags["COST"] = "?"
    if change == "invalid_damage": tags["DAMAGE"] = "?"
    if change == "bool_attack": tags["ATK"] = True
    if change == "spell": tags["CARDTYPE"] = "SPELL"
    assert engine.locate_hand(s, 10) == (.5, .95)  # Existing full-title path remains available.
    assert engine.hover_contexts == [("威严的阿努比萨斯", None)]


@pytest.mark.parametrize("title,score,other_name", [
    ("", .99, "其他手牌"),  # short rules alone cannot identify a card
    ("威严的阿努比萨斯", .84, "其他手牌"),
    ("威严阿努", .99, "其他手牌"),  # below the existing .82 name threshold
    ("威严的阿努比萨斯呀", .99, "威严的阿努比萨斯啊"),  # competitive name margin below .13
    ("景区代泊", .99, "景区代泊"),  # recovered neighbour is not the wanted card
])
def test_locate_hand_recovered_title_preserves_name_confidence_and_competition_gates(engine, title, score, other_name):
    s, _, _, _, calls = recovered_hover_fixture(engine, title, score, other_name)
    with pytest.raises(CardNotRecognized):
        engine.locate_hand(s, 10)
    assert calls and len(calls) <= 6
    assert engine.driver.clicks == []
