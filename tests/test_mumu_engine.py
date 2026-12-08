"""Engine-level device binding, gestures and verified startup controls, without ADB input."""
import ctypes
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lushi import backend, mumu_logs
from lushi.config import Config, decks
from lushi.driver import InputPaused
from lushi.engine import Engine
from lushi.licensing import LicenseError
from lushi.policy import Action
from lushi.state import Choice, GameState
from lushi.vision import Scene, TextBox
from test_legal_alternatives import action_for, replay_context
from test_mumu_logs import CREATE, Guest


@pytest.mark.parametrize("failure", ["refresh", "require"])
def test_denied_license_never_opens_an_emulator(tmp_path, monkeypatch, failure):
    order, events = [], []

    def gate(stage):
        order.append(stage)
        if stage == failure:
            raise LicenseError("尚未激活", "NOT_ACTIVATED")

    manager = SimpleNamespace(refresh_if_needed=lambda: gate("refresh"), require_valid=lambda: gate("require"))
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: manager)
    monkeypatch.setattr("lushi.mumu.MuMuDevice.connect", lambda *args: pytest.fail("未授权就连接模拟器"))
    monkeypatch.setattr("lushi.engine.WindowsDriver", lambda *args, **kw: pytest.fail("选错平台"))
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    engine = Engine(Config(backend="mumu", mode="arena", mumu_index=2), events.append)
    engine.run()
    assert order == (["refresh"] if failure == "refresh" else ["refresh", "require"])
    assert any(e.get("event") == "error" and e["message"] == "尚未激活" for e in events)
    assert engine.driver is None and engine.mumu_logs is None
    assert events[-1]["event"] == "finished"


@pytest.mark.parametrize("foreground", [True, False])
def test_observation_uses_selected_android_log_without_authorization_or_input(tmp_path, monkeypatch, foreground):
    windows = tmp_path / "windows"
    windows_logs = windows / "Logs" / "Hearthstone_2026_12_01_22_00_00"
    windows_logs.mkdir(parents=True)
    player = "D 12:00:00 GameState.DebugPrintGame() - PlayerID=1, PlayerName={}\n"
    (windows_logs / "Power.log").write_bytes(CREATE + player.format("桌面").encode())
    guest = Guest(3)
    guest.instance.name = "Android 3"
    guest.put("Power.log", CREATE + player.format("安卓").encode())
    guest.game_focused = lambda: foreground
    guest.activate = lambda: pytest.fail("只读观察启动了游戏")
    connected, events = [], []

    def connect(directory, index):
        connected.append((directory, index))
        return guest

    def read_only_mirror(device):
        assert device is guest
        return mirror_type(device, tmp_path / "android-logs")

    mirror_type = mumu_logs.MuMuLogs
    if hasattr(ctypes, "windll"):
        monkeypatch.setattr(ctypes.windll.user32, "GetAsyncKeyState", lambda _: 0)
    monkeypatch.setattr("lushi.mumu.MuMuDevice.connect", connect)
    monkeypatch.setattr(mumu_logs, "MuMuLogs", read_only_mirror)
    monkeypatch.setattr("lushi.engine.DATA", tmp_path / "runtime")
    monkeypatch.setattr("lushi.engine.WindowsDriver", lambda *a, **kw: pytest.fail("选错平台"))
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: pytest.fail("观察请求授权"))
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    catalog = type("Catalog", (), {"__len__": lambda _: 1, "enrich": lambda self, state: None})
    monkeypatch.setattr("lushi.cards.Cards", catalog)
    monkeypatch.setattr("lushi.policy.Policy", lambda *args, **kwargs: None)
    config = Config(backend="mumu", mumu_dir=str(tmp_path), mumu_index=3, install_dir=str(windows), auto_focus=True)
    engine = Engine(config, events.append)
    engine.pause = lambda seconds: engine.stop()
    engine.run(observe=True)
    assert not [e for e in events if e["event"] == "error"]
    assert connected == [(str(tmp_path), 3)] and engine.driver.read_only
    assert isinstance(engine.follower, mumu_logs.MuMuLogFollower)
    assert engine.follower.parser.state.player_names == {1: "安卓"}
    assert Path(engine.log_install_dir) == engine.mumu_logs.install_dir == engine.follower.path.parent.parent.parent
    assert guest.writes == [] and guest.ranges
    assert any(e.get("phase") == ("仅观察" if foreground else "暂停输入") for e in events)


def test_cached_decks_and_arena_accounting_are_partitioned_without_a_device_connection(tmp_path, monkeypatch):
    desktop = Config(install_dir=str(tmp_path / "desktop"))
    first = replace(desktop, backend="mumu", mumu_index=0)
    second = replace(first, mumu_index=5)
    monkeypatch.setattr(backend, "open_mumu", lambda *_: pytest.fail("查询本地路径时连接了设备"))
    assert backend.arena_data_root(desktop, tmp_path) == tmp_path
    assert backend.deck_install(desktop, sync=True) == desktop.install_dir
    roots = {backend.arena_data_root(c, tmp_path) for c in (first, second)}
    assert len(roots) == 2 and all(tmp_path in root.parents for root in roots)
    assert len({backend.deck_install(c) for c in (desktop, first, second)}) == 3
    for cfg in (first, second):
        assert Path(backend.deck_install(cfg)) == backend.arena_data_root(cfg)


def test_deck_refresh_reads_the_selected_instances_deck_log_each_time(tmp_path, monkeypatch):
    guests = {index: Guest(index) for index in (0, 2)}
    calls, roots = [], []
    mirror_type = mumu_logs.MuMuLogs
    monkeypatch.setattr(mumu_logs, "MuMuLogs", lambda device: mirror_type(device, tmp_path))

    def connect(directory, index):
        calls.append((directory, index))
        return guests[index]

    monkeypatch.setattr("lushi.mumu.MuMuDevice.connect", connect)
    for index, guest in guests.items():
        name = f"实例 {index} 的卡组"
        guest.put("Decks.log", f"I 12:00:00 ### {name}\nI 12:00:00 # Deck ID: 3\nI 12:00:00 AAECAAAAAA==\n".encode())
        config = Config(backend="mumu", mumu_dir=str(tmp_path), mumu_index=index)
        root = backend.deck_install(config, sync=True)
        assert Path(root) == backend.arena_data_root(config, tmp_path)
        assert [d["name"] for d in decks(root)] == [name]
        roots.append(root)
    assert calls == [(str(tmp_path), 0), (str(tmp_path), 2)]
    assert roots[0] != roots[1] and decks(roots[0])[0]["name"] == "实例 0 的卡组"


def bind_preview(engine, *, fail=None):
    trace, held = [], set()

    @contextmanager
    def preview(point):
        assert not held
        held.add(point)
        trace.append("down")
        try:
            yield
        finally:
            held.remove(point)
            trace.append("cancel")

    def capture():
        assert len(held) == 1, "预览截图只能在按住源手牌时采集"
        trace.append("capture")
        if fail == "capture":
            raise RuntimeError("capture failed")
        return object()

    def read(_):
        assert not held, "开始耗时的 OCR 前需先取消手势"
        trace.append("ocr")
        if fail == "ocr":
            raise RuntimeError("ocr failed")
        return Scene([]) if fail == "unrecognized" else engine.read_scene()

    engine.driver.preview, engine.driver.capture = preview, capture
    engine.vision = SimpleNamespace(read=read, read_hover_title=lambda *args: Scene([]))
    return trace


@pytest.mark.parametrize("platform", ["windows", "mumu"])
@pytest.mark.parametrize("kind", ["attack", "play"])
def test_replayed_legal_action_dispatches_one_gesture_and_waits_for_receipt(tmp_path, kind, platform):
    engine, state = replay_context(tmp_path, "paladin-duplicate-tokens-20261116.json")
    engine.config.backend = platform
    interactions = []
    engine.driver.click = lambda point: interactions.append(("click", point))
    engine.driver.drag = lambda start, end: interactions.append(("drag", start, end))
    preview_trace = bind_preview(engine)
    if kind == "attack":
        action = next(a for a in engine.policy.last_candidates if a.kind == kind and a.source == 107 and a.target == 119)
        source, target = (.48, .58), (.53, .37)
        engine.layout.entity = lambda _, eid: {action.source: source, action.target: target}[eid]
    else:
        action = action_for(engine, state, source=106, target=107)
        source, target = (.51, .96), (.55, .57)
    engine.policy = SimpleNamespace(strategy="balanced", choose=lambda _: action)
    engine.game_tick(state)
    assert interactions == ([("drag", source, target)] if platform == "mumu" else [("click", source), ("click", target)])
    assert preview_trace == (["down", "capture", "cancel", "ocr"] if platform == "mumu" and kind == "play" else [])
    assert engine.stats["actions"] == 1 and not engine.pending["confirmed"]
    state.sent_action_version += 1
    state.last_sent_action = dict(source=action.source, target=action.target, index=action.option_index, sub_index=-1,
                                  matched=True, kind="POWER", card_id=state.entity(action.source).card_id,
                                  options_id=state.options_id, options_version=state.options_version)
    engine.verify_sent(state)
    assert engine.pending["confirmed"] and engine.pending["actual_source"] == action.source


@pytest.mark.parametrize("failure", ["capture", "ocr", "unrecognized"])
def test_mobile_hand_preview_is_cancelled_before_any_unverified_play(tmp_path, failure):
    engine, state = replay_context(tmp_path, "paladin-duplicate-tokens-20261116.json")
    engine.config.backend = "mumu"
    action = action_for(engine, state, source=106, target=107)
    engine.policy = SimpleNamespace(strategy="balanced", choose=lambda _: action)
    engine.driver.click = engine.driver.drag = lambda *args: pytest.fail("源手牌未经核实，不得出牌")
    trace = bind_preview(engine, fail=failure)
    if failure == "unrecognized":
        engine.game_tick(state)
        assert trace and trace == ["down", "capture", "cancel", "ocr"] * trace.count("down")
        assert any(e.get("outcome") == "source-unrecognized" for e in engine.events)
    else:
        with pytest.raises(RuntimeError, match=failure + " failed"):
            engine.game_tick(state)
        assert trace == ["down", "capture", "cancel"] + (["ocr"] if failure == "ocr" else [])
    assert engine.pending is None and engine.stats["actions"] == 0


# OCR centres from the actual local MuMu startup.png, landing.png and current-game.png.
STARTUP = {
    "mumu_acceleration": (
        TextBox("是否为《炉石传说》开启MuMu加速服务？", .993, .4445, .3850),
        TextBox("不加速", .999, .3909, .6166), TextBox("立即加速", .999, .6095, .6166),
        TextBox("点击开始", .999, .5016, .8083)),
    "landing": (
        TextBox("抵制不良游戏", .999, .3708, .4582), TextBox("注意自我保护", 1., .3711, .5229),
        TextBox("点击开始", 1., .5020, .8084)),
    "battle_pass_offer": (
        TextBox("炉石通行证：", .999, .3265, .5775), TextBox("在商店", .996, .6807, .6187),
        TextBox("关闭", .974, .5052, .7248)),
}
CONTROL = {"mumu_acceleration": "不加速", "landing": "点击开始", "battle_pass_offer": "关闭"}


def startup_engine(scene, backend_name="mumu"):
    engine = Engine(Config(backend=backend_name))
    clicks = []
    engine.driver = SimpleNamespace(click=clicks.append)
    engine.pause = lambda _: None
    engine.read_scene = lambda **_: scene
    return engine, clicks


@pytest.mark.parametrize("panel", STARTUP)
def test_android_menu_uses_only_the_verified_startup_control(panel):
    boxes = STARTUP[panel]
    button = next(b for b in boxes if b.text == CONTROL[panel])
    scene = Scene(list(boxes))
    assert scene.kind == panel
    engine, clicks = startup_engine(scene)
    for _ in range(3):
        engine.menu_tick(GameState())
    with pytest.raises(RuntimeError, match="启动页"):
        engine.menu_tick(GameState())
    assert clicks == [(button.x, button.y)] * 3
    desktop, clicks = startup_engine(scene, "windows")
    desktop.menu_tick(GameState())
    assert not clicks


@pytest.mark.parametrize("panel", STARTUP)
@pytest.mark.parametrize("change", ["low-confidence", "missing", "outside", "duplicate"])
def test_invalid_startup_button_cannot_click_a_purchase_or_fall_through_to_a_stale_result(panel, change):
    boxes = list(STARTUP[panel])
    button = next(b for b in boxes if b.text == CONTROL[panel])
    boxes.remove(button)
    if change == "low-confidence":
        boxes.append(replace(button, score=.68))
    elif change == "outside":
        boxes.append(replace(button, x=.88))
    elif change == "duplicate":
        boxes.extend((button, replace(button, x=button.x + .02)))
    if panel == "landing" and change == "missing":
        # The health notice alone is visible during the transition before the button appears.
        boxes.append(TextBox("享受健康生活。", .997, .6038, .6539))
    elif panel != "landing":
        boxes.extend((TextBox("传统对战", .98, .5, .34), TextBox("酒馆战棋", .98, .5, .44)))
    engine, clicks = startup_engine(Scene(boxes))
    state = GameState()
    state.game.tags["STATE"] = "COMPLETE"
    engine.completed.add((engine.follower.generation, state.game_number))
    engine.menu_tick(state)
    assert not clicks


# OCR from the real 1920 × 1092 Android frame saved after turn 14 of the 23:19 game.
OFFLINE = (
    TextBox("重新连接", .9987, .5010, .2311), TextBox("当前处于离线状态", .9992, .5010, .5412),
    TextBox("你需要重新连接才能继续游戏。不", .9972, .5003, .6098),
    TextBox("过你仍可以离线浏览你的收藏。", .9989, .4941, .6527),
    TextBox("重新连接", .9993, .4163, .7557), TextBox("取消", .9999, .5762, .7580),
)
RECONNECT = OFFLINE[4].x, OFFLINE[4].y
HUB = (TextBox("传统对战", .99, .5, .34), TextBox("酒馆战棋", .99, .5, .44))


@pytest.mark.parametrize("part,mod", [(0, None), (0, {"y": .48}), (1, None), (1, {"score": .64}),
                                     (2, None), (3, {"text": "或使用其他登录方式。"}), (4, None),
                                     (4, {"y": .32}), (4, {"x": .58}), (4, {"score": .73}),
                                     (4, "duplicate"), (5, None), (5, {"y": .705}), (5, {"x": .43})])
def test_partial_offline_panel_never_clicks_title_cancel_or_underlying_lobby(part, mod):
    boxes = list(OFFLINE)
    old = boxes.pop(part)
    if mod == "duplicate":
        boxes.extend((old, replace(old, x=old.x+.015)))
    elif mod:
        boxes.append(replace(old, **mod))
    scene = Scene(boxes + list(HUB))
    assert scene.mumu_offline_notice and scene.mumu_reconnect_control() is None
    engine, clicks = startup_engine(scene)
    engine.menu_tick(GameState())
    assert not clicks and engine.mumu_reconnect.attempts == 0


def test_reconnect_interval_and_budget_survive_blank_frames(monkeypatch):
    clock = [0.]
    monkeypatch.setattr("lushi.engine.time.monotonic", lambda: clock[0])
    engine, clicks = startup_engine(Scene(list(OFFLINE)))
    state = GameState()
    engine.retry_after = 120  # Match cooldown may still be active when the network dialog opens.
    for now in (0, 4, 10, 19, 20, 29):
        clock[0] = now
        engine.read_scene = lambda **_: Scene(list(OFFLINE))
        engine.menu_tick(state)
        engine.read_scene = lambda **_: Scene([])
        engine.menu_tick(state)
    clock[0] = 30
    engine.read_scene = lambda **_: Scene(list(OFFLINE))
    with pytest.raises(RuntimeError, match="三次重连"):
        engine.menu_tick(state)
    assert clicks == [RECONNECT]*3


def test_offline_unreadable_timeout_and_login_prompt_send_no_input(monkeypatch):
    clock = [0.]
    monkeypatch.setattr("lushi.engine.time.monotonic", lambda: clock[0])
    engine, clicks = startup_engine(Scene([OFFLINE[0]]))
    engine.menu_tick(GameState())
    engine.read_scene = lambda **_: Scene([TextBox("输入验证码", .99, .5, .5), *HUB])
    with pytest.raises(RuntimeError, match="手动登录"):
        engine.menu_tick(GameState())
    clock[0] = 91
    engine.read_scene = lambda **_: Scene([])
    with pytest.raises(RuntimeError, match="网络连接"):
        engine.menu_tick(GameState())
    assert not clicks


@pytest.mark.parametrize("lobby", ["hub", "decks"])
def test_reconnect_after_loss_counts_replayed_game_once_and_stops_at_lobby(tmp_path, monkeypatch, lobby):
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    engine, clicks = startup_engine(Scene([]))
    engine.session_file = tmp_path / "session.jsonl"
    engine.follower.path = tmp_path / "Logs/Hearthstone_2026_12_01_23_00_00/Power.log"
    state = GameState()
    state.local_id, state.players = 1, {1: 2, 2: 3}
    state.create_clock = "23:22:01.0123456"
    state.game_type, state.format_type = "GT_CASUAL", "FT_STANDARD"
    state.game.tags.update(STATE="COMPLETE", TURN="14")
    state.entity(2).tags["PLAYSTATE"] = "LOST"

    def frame(*boxes):
        engine.read_scene = lambda **_: Scene(list(boxes))
        engine.menu_tick(state)

    frame()  # The first frame after Power reports the loss may be an animation.
    frame(TextBox("登录失败", .99, .5, .51))
    assert not clicks and engine.stats["games"] == 1
    frame(TextBox("战败！", .98, .5, .37))
    frame(*OFFLINE)
    assert clicks == [(.5, .37), RECONNECT]
    engine.follower.generation += 1  # A mirror replacement replays the same completed CREATE_GAME.
    frame()
    frame(OFFLINE[-1], *HUB)  # Bottom-right Cancel is still fading over the lobby.
    assert clicks == [(.5, .37), RECONNECT]
    frame(*STARTUP["landing"])
    assert clicks[-1] == (.5020, .8084)
    if lobby == "hub":
        frame(*HUB)
    else:
        frame(TextBox("选择套牌", .99, .4, .15), TextBox("开始", .99, .75, .82))
    assert clicks == [(.5, .37), RECONNECT, (.5020, .8084)]
    assert engine.stop_event.is_set() and engine.stats["games"] == engine.stats["losses"] == 1
    records = [json.loads(s) for s in (tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1 and records[0]["result"] == "LOST" and records[0]["turns"] == 14


def test_windows_settlement_keeps_its_original_fallback():
    engine, clicks = startup_engine(Scene(list(OFFLINE)), "windows")
    state = GameState()
    state.game.tags["STATE"] = "COMPLETE"
    engine.completed.add((engine.follower.generation, state.game_number))
    engine.menu_tick(state)
    assert clicks == [(.5, .82)]


@pytest.mark.parametrize("phase", ["turn", "mulligan", "timeline"])
def test_offline_notice_blocks_underlying_battle_controls_at_existing_ocr_reads(tmp_path, phase):
    engine, state = replay_context(tmp_path, "paladin-duplicate-tokens-20261116.json")
    engine.config.backend = "mumu"
    underlay = [TextBox("结束回合", .99, .80, .45), TextBox("起始手牌", .99, .5, .2),
                TextBox("确认", .99, .5, .75), TextBox("时间线", .99, .26, .67),
                TextBox("回溯", .99, .20, .74), TextBox("维持", .99, .32, .74)]
    if phase != "turn":
        state.player_names[state.local_id] = "本方"
        if phase == "mulligan":
            choice = Choice(77, "本方", "MULLIGAN", 0, 1, [106])
        else:
            choice = Choice(77, "本方", "GENERAL", 1, 1, [1001, 1002])
            for eid, cid in ((1001, "TIME_000ta"), (1002, "TIME_000tb")):
                card = state.entity(eid)
                card.tags.update(CONTROLLER=str(state.local_id), ZONE="SETASIDE")
                card.card_id = cid
            engine.policy = SimpleNamespace(choose=lambda _: Action("choice", source=1001, choice_index=0))
        state.choices[77] = choice
    clicks, captures = [], []
    engine.driver.click = clicks.append
    engine.driver.drag = lambda *args: pytest.fail("向离线弹层发送了战局拖动")
    current = [Scene(list(OFFLINE) + underlay)]
    engine.driver.capture = lambda: captures.append(1) or SimpleNamespace(save=lambda _: None)
    engine.vision = SimpleNamespace(read=lambda _: current[0])
    engine.read_scene = Engine.read_scene.__get__(engine)
    with pytest.raises(InputPaused, match="离线"):
        engine.game_tick(state)
    assert not clicks and len(captures) == 1 and engine.mumu_reconnect is not None
    current[0] = Scene([OFFLINE[0], *underlay])
    engine.game_tick(state)
    assert not clicks and engine.mumu_reconnect is not None
    current[0] = Scene(list(OFFLINE) + underlay)
    engine.game_tick(state)
    assert clicks == [RECONNECT]
    current[0] = Scene(underlay)
    engine.game_tick(state)
    assert clicks == [RECONNECT] and engine.mumu_reconnect is None
