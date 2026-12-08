import ctypes
from ctypes import wintypes
import threading
from types import SimpleNamespace
import pytest
from lushi.driver import WindowsDriver, Input, InputPaused, EmergencyStop, CursorNotSettled
from lushi.driver import PointOccluded, neutral_pointer


def driver(**overrides):
    d = object.__new__(WindowsDriver)
    d.stop_event = threading.Event()
    d.hwnd = 123
    d.read_only = False
    d.authorization_check = lambda: {}
    methods = dict(GetAsyncKeyState=lambda key: 0, IsWindow=lambda hwnd: True,
                   GetForegroundWindow=lambda: 123, IsIconic=lambda hwnd: False,
                   WindowFromPoint=lambda point: 123, GetAncestor=lambda hwnd, level: 123)
    methods.update(overrides)
    d.user32 = SimpleNamespace(**methods)
    return d


def test_background_window_rejects_input():
    with pytest.raises(InputPaused, match="前台"):
        driver(GetForegroundWindow=lambda: 456).guard((100, 100))


def test_occluded_target_rejects_input():
    with pytest.raises(InputPaused, match="遮挡"):
        driver(GetAncestor=lambda hwnd, level: 456).guard((100, 100))


@pytest.mark.parametrize("cancel", [False, True])
def test_optional_pointer_clear_uses_an_uncovered_margin(cancel):
    attempts = []
    def act(point, right=False):
        attempts.append((point, right))
        if point[0] > .5:
            raise PointOccluded("覆盖")
    neutral_pointer(SimpleNamespace(move=act, click=act), cancel=cancel)
    assert len(attempts) == 2 and attempts[-1][0][0] < .1
    assert all(right == cancel for _, right in attempts)


def test_closed_window_stops_input():
    with pytest.raises(EmergencyStop):
        driver(IsWindow=lambda hwnd: False).guard()


@pytest.mark.parametrize("key_state", [0x8000, 1])
def test_held_or_recently_pressed_f8_stops(key_state):
    d = driver(GetAsyncKeyState=lambda key: key_state)
    with pytest.raises(EmergencyStop):
        d.stopped()
    assert d.stop_event.is_set()


def test_stop_button_prevents_further_input():
    d = driver()
    d.stop_event.set()
    with pytest.raises(EmergencyStop):
        d.guard()


def movement_driver(monkeypatch, *, delivers=True):
    state = {"cursor": (100, 100), "events": [], "time": 0.0}
    def cursor_position(pointer):
        point = ctypes.cast(pointer, ctypes.POINTER(wintypes.POINT)).contents
        point.x, point.y = state["cursor"]
        return 1
    def send(count, pointer, size):
        event = ctypes.cast(pointer, ctypes.POINTER(Input)).contents
        state["events"].append(event.data.mi.dwFlags)
        if delivers and event.data.mi.dwFlags == 0xC001:
            state["cursor"] = (round(event.data.mi.dx * 1919 / 65535),
                               round(event.data.mi.dy * 1079 / 65535))
        return 1
    def sleep(seconds):
        state["time"] += seconds
    d = driver(GetPhysicalCursorPos=cursor_position, SendInput=send,
               GetSystemMetrics=lambda index: {76: 0, 77: 0, 78: 1920, 79: 1080}[index])
    d.rect = lambda: (0, 0, 1920, 1080)
    monkeypatch.setattr("lushi.driver.time.monotonic", lambda: state["time"])
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    return d, state


@pytest.mark.parametrize("action,args", [("click", ((.5, .5),)),
                                        ("drag", ((.5, .5), (.6, .6)))])
def test_accepted_movement_without_cursor_delivery_never_presses(monkeypatch, action, args):
    d, state = movement_driver(monkeypatch, delivers=False)
    with pytest.raises(CursorNotSettled, match="鼠标未到达目标位置"):
        getattr(d, action)(*args)
    assert state["events"] == [0xC001] * 3
    assert .9 <= state["time"] < 1.1


def test_delivered_movement_allows_click(monkeypatch):
    d, state = movement_driver(monkeypatch)
    d.click((.5, .5))
    assert state["cursor"] == (960, 540)
    assert state["events"] == [0xC001, 0x0002, 0x0004]


def test_cursor_moved_during_hover_never_presses(monkeypatch):
    d, state = movement_driver(monkeypatch)
    def sleep(seconds):
        state["time"] += seconds
        if seconds == .18:
            state["cursor"] = (100, 100)
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    with pytest.raises(CursorNotSettled, match="鼠标未到达目标位置"):
        d.click((.5, .5))
    assert state["events"] == [0xC001] * 3


@pytest.mark.parametrize("action,args,delay", [("click", ((.5, .5),), .18),
                                             ("drag", ((.5, .5), (.6, .6)), .12)])
def test_transient_hover_drift_is_repositioned_before_press(monkeypatch, action, args, delay):
    d, state = movement_driver(monkeypatch)
    drifted = False
    def sleep(seconds):
        nonlocal drifted
        state["time"] += seconds
        if seconds == delay and not drifted:
            state["cursor"] = (100, 100)
            drifted = True
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    getattr(d, action)(*args)
    assert state["events"][:3] == [0xC001, 0xC001, 0x0002]
    assert state["events"][-1] == 0x0004


@pytest.mark.parametrize("stop_kind", ["f8", "focus"])
def test_hover_reposition_never_bypasses_stop_or_foreground_guard(monkeypatch, stop_kind):
    d, state = movement_driver(monkeypatch)
    def sleep(seconds):
        state["time"] += seconds
        if seconds == .18:
            state["cursor"] = (100, 100)
            if stop_kind == "f8":
                d.user32.GetAsyncKeyState = lambda key: 0x8000
            else:
                d.user32.GetForegroundWindow = lambda: 456
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    expected = EmergencyStop if stop_kind == "f8" else InputPaused
    with pytest.raises(expected):
        d.click((.5, .5))
    assert state["events"] == [0xC001]


def test_delayed_cursor_delivery_is_observed_before_press(monkeypatch):
    d, state = movement_driver(monkeypatch, delivers=False)
    def sleep(seconds):
        state["time"] += seconds
        if state["time"] >= .05:
            state["cursor"] = (960, 540)
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    d.click((.5, .5))
    assert state["events"] == [0xC001, 0x0002, 0x0004]


def test_unreadable_cursor_never_presses(monkeypatch):
    d, state = movement_driver(monkeypatch)
    d.user32.GetPhysicalCursorPos = lambda pointer: 0
    with pytest.raises(RuntimeError, match="无法确认鼠标位置"):
        d.click((.5, .5))
    assert state["events"] == [0xC001]


def test_stop_remains_effective_while_waiting_for_cursor(monkeypatch):
    d, state = movement_driver(monkeypatch, delivers=False)
    def sleep(seconds):
        state["time"] += seconds
        d.stop_event.set()
    monkeypatch.setattr("lushi.driver.time.sleep", sleep)
    with pytest.raises(EmergencyStop):
        d.click((.5, .5))
    assert state["events"] == [0xC001]


def test_failed_drag_movement_releases_button(monkeypatch):
    d, state = movement_driver(monkeypatch)
    send = d.user32.SendInput
    def stop_delivering_after_press(count, pointer, size):
        event = ctypes.cast(pointer, ctypes.POINTER(Input)).contents
        if 0x0002 in state["events"] and event.data.mi.dwFlags == 0xC001:
            state["events"].append(event.data.mi.dwFlags)
            return 1
        return send(count, pointer, size)
    d.user32.SendInput = stop_delivering_after_press
    with pytest.raises(RuntimeError, match="鼠标未到达目标位置"):
        d.drag((.5, .5), (.8, .8))
    assert state["events"] == [0xC001, 0x0002, 0xC001, 0x0004]
