"""No real Windows input: every native API and game surface is a local fake."""
import ctypes
from types import SimpleNamespace
import threading

import pytest

from lushi.config import Config
from lushi.driver import Input, InputPaused, WindowsDriver
from lushi.engine import Engine
from lushi.licensing import LicenseError
from lushi.state import GameState
from lushi.vision import Scene


@pytest.mark.parametrize("mode", ["casual", "standard", "arena"])
@pytest.mark.parametrize("reject_at", ["refresh", "require"])
def test_automatic_run_requires_license_before_driver_initialization(tmp_path, monkeypatch, mode, reject_at):
    calls, events = [], []
    def denied(stage):
        calls.append(stage)
        if stage == reject_at:
            raise LicenseError("尚未激活", "NOT_ACTIVATED")
        return {}
    manager = SimpleNamespace(refresh_if_needed=lambda: denied("refresh"), require_valid=lambda: denied("require"))
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: manager)
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    def forbidden_driver(*args, **kwargs):
        calls.append("driver")
        raise AssertionError("Unlicensed run created an input driver")
    monkeypatch.setattr("lushi.engine.WindowsDriver", forbidden_driver)
    config = Config(backend="windows", mode=mode)
    config.validate = lambda: None
    engine = Engine(config, emit=events.append)
    engine.run()
    assert "driver" not in calls
    assert any(event.get("event") == "error" and "尚未激活" in event.get("message", "") for event in events)
    assert events[-1]["event"] == "finished"


def test_observe_can_read_without_license_and_cannot_input(tmp_path, monkeypatch):
    calls = []
    def forbidden_manager():
        raise AssertionError("Read-only observe requested licensing")
    class ReadDriver:
        def __init__(self, stop_event, install_dir, *, read_only=False):
            assert read_only is True
            calls.append("driver-read-only")
        def stopped(self): pass
        def foreground(self): return True
        def capture(self): calls.append("capture"); return object()
        def activate(self): raise AssertionError("Observe activated the window")
        def click(self, *args, **kwargs): raise AssertionError("Observe sent input")
    class Cards:
        def __len__(self): return 1
        def enrich(self, state): return state
    monkeypatch.setattr("lushi.licensing.LicenseManager", forbidden_manager)
    monkeypatch.setattr("lushi.engine.WindowsDriver", ReadDriver)
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    monkeypatch.setattr("lushi.cards.Cards", Cards)
    monkeypatch.setattr("lushi.policy.Policy", lambda *args, **kwargs: None)
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    config = Config(backend="windows")
    config.validate = lambda: None
    engine = Engine(config)
    engine.follower = SimpleNamespace(poll=lambda: None, parser=SimpleNamespace(state=GameState()), generation=1)
    def read_once(state):
        engine.driver.capture()
        engine.stop()
    engine.observe = read_once
    engine.run(observe=True)
    assert calls == ["driver-read-only", "capture"]


def fake_native_driver(monkeypatch, *, read_only=False, authorized=True):
    driver = object.__new__(WindowsDriver)
    driver.stop_event = threading.Event()
    driver.hwnd = 123
    driver.read_only = read_only
    state = {"valid": authorized, "checks": 0, "events": [], "expire_on": None, "cursor": (0, 0)}
    def require_valid():
        state["checks"] += 1
        if not state["valid"]:
            raise LicenseError("授权已到期", "LEASE_EXPIRED")
        return {}
    def send(count, pointer, size):
        value = ctypes.cast(pointer, ctypes.POINTER(Input)).contents
        flags = value.data.mi.dwFlags if value.type == 0 else value.data.ki.dwFlags
        event = (value.type, flags)
        state["events"].append(event)
        if event == (0, 0xC001):
            state["cursor"] = (round(value.data.mi.dx * 1919 / 65535),
                               round(value.data.mi.dy * 1079 / 65535))
        if event == state["expire_on"]:
            state["valid"] = False
        return 1
    def cursor_position(pointer):
        point = ctypes.cast(pointer, ctypes.POINTER(ctypes.wintypes.POINT)).contents
        point.x, point.y = state["cursor"]
        return 1
    driver.authorization_check = require_valid
    driver.rect = lambda: (0, 0, 1920, 1080)
    driver.user32 = SimpleNamespace(
        GetAsyncKeyState=lambda key: 0, IsWindow=lambda hwnd: True,
        GetForegroundWindow=lambda: 123, IsIconic=lambda hwnd: False,
        WindowFromPoint=lambda point: 123, GetAncestor=lambda hwnd, level: 123,
        GetSystemMetrics=lambda index: {76: 0, 77: 0, 78: 1920, 79: 1080}[index],
        GetPhysicalCursorPos=cursor_position,
        SendInput=send, ShowWindow=lambda *args: state["events"].append("show"),
        SetForegroundWindow=lambda *args: state["events"].append("activate"))
    monkeypatch.setattr("lushi.driver.time.sleep", lambda seconds: None)
    return driver, state


@pytest.mark.parametrize("read_only", [False, True])
def test_constructor_installs_default_license_gate_except_read_only(monkeypatch, read_only):
    calls = []
    manager = SimpleNamespace(require_valid=lambda: calls.append("checked"))
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: calls.append("manager") or manager)
    class FakeDLL:
        def __getattr__(self, name):
            function = lambda *args: 0
            setattr(self, name, function)
            return function
    monkeypatch.setattr("lushi.driver.C.WinDLL", lambda *args, **kwargs: FakeDLL(), raising=False)
    monkeypatch.setattr("lushi.driver.os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(WindowsDriver, "find_window", lambda self: 123)
    driver = WindowsDriver(threading.Event(), ".", read_only=read_only)
    if read_only:
        assert driver.authorization_check is None
        assert calls == []
    else:
        driver.authorization_check()
        assert calls == ["manager", "checked"]


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("input_kind", ["mouse-down", "mouse-up-without-down", "move"])
def test_native_helpers_cannot_bypass_license_or_read_only(monkeypatch, read_only, input_kind):
    driver, state = fake_native_driver(monkeypatch, read_only=read_only, authorized=False)
    expected = InputPaused if read_only else LicenseError
    with pytest.raises(expected):
        if input_kind == "move":
            driver._move((500, 500))
        else:
            driver._mouse(0x0002 if input_kind == "mouse-down" else 0x0004)
    assert state["events"] == []


@pytest.mark.parametrize("action", ["move", "click", "drag", "escape", "activate"])
def test_expired_license_blocks_every_public_input_entry(monkeypatch, action):
    driver, state = fake_native_driver(monkeypatch, authorized=False)
    params = {"move": ((.5, .5),), "click": ((.5, .5),), "drag": ((.5, .5), (.6, .6)),
              "escape": (), "activate": ()}
    with pytest.raises(LicenseError, match="授权已到期"):
        getattr(driver, action)(*params[action])
    assert state["events"] == []


@pytest.mark.parametrize("action", ["move", "click", "drag", "escape", "activate"])
def test_read_only_driver_rejects_all_inputs_even_with_valid_license(monkeypatch, action):
    driver, state = fake_native_driver(monkeypatch, read_only=True)
    params = {"move": ((.5, .5),), "click": ((.5, .5),), "drag": ((.5, .5), (.6, .6)),
              "escape": (), "activate": ()}
    with pytest.raises(InputPaused, match="只读"):
        getattr(driver, action)(*params[action])
    assert state["events"] == [] and state["checks"] == 0


def test_read_only_capture_targets_game_even_when_covered(monkeypatch):
    driver, state = fake_native_driver(monkeypatch, read_only=True, authorized=False)
    marker = object()
    calls = []
    def capture(hwnd, width, height):
        calls.append((hwnd, width, height))
        return marker
    monkeypatch.setattr("lushi.window_capture.capture_client", capture)
    driver.user32.GetForegroundWindow = lambda: 456
    assert driver.capture() is marker
    assert calls == [(123, 1920, 1080)]
    assert state["checks"] == 0 and state["events"] == []
    driver.user32.IsIconic = lambda hwnd: True
    with pytest.raises(InputPaused, match="最小化"):
        driver.capture()
    assert len(calls) == 1


def test_play_capture_still_requires_foreground(monkeypatch):
    driver, _ = fake_native_driver(monkeypatch)
    driver.user32.GetForegroundWindow = lambda: 456
    with pytest.raises(InputPaused, match="前台"):
        driver.capture()


def test_click_rechecks_license_after_hover_before_button_down(monkeypatch):
    driver, state = fake_native_driver(monkeypatch)
    state["expire_on"] = (0, 0xC001)  # Expire immediately after the movement.
    with pytest.raises(LicenseError):
        driver.click((.5, .5))
    assert state["checks"] >= 2
    assert (0, 0x0002) not in state["events"]


def test_drag_expiry_releases_pressed_button_without_further_movement(monkeypatch):
    driver, state = fake_native_driver(monkeypatch)
    state["expire_on"] = (0, 0x0002)
    with pytest.raises(LicenseError):
        driver.drag((.4, .5), (.6, .5))
    assert state["events"][-2:] == [(0, 0x0002), (0, 0x0004)]


def test_key_release_remains_possible_after_expiry(monkeypatch):
    driver, state = fake_native_driver(monkeypatch)
    state["expire_on"] = (1, 0)
    driver.escape()
    assert state["events"] == [(1, 0), (1, 2)]


def test_missing_authorization_callback_never_allows_input(monkeypatch):
    driver, state = fake_native_driver(monkeypatch)
    del driver.authorization_check
    with pytest.raises(LicenseError) as error:
        driver.click((.5, .5))
    assert error.value.code == "LICENSE_REQUIRED"
    assert state["events"] == []


@pytest.mark.parametrize("command,observe", [("run", False), ("observe", True)])
@pytest.mark.parametrize("mode", ["casual", "standard", "arena"])
def test_cli_runtime_entries_delegate_to_same_engine_gate(monkeypatch, command, observe, mode):
    import lushi.__main__ as cli
    calls = []
    class EngineEntry:
        def __init__(self, config, emit): self.config = config
        def run(self, *, observe=False): calls.append((self.config.mode, observe))
        def stop(self): pass
    monkeypatch.setattr("lushi.engine.Engine", EngineEntry)
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: Config(backend="windows")))
    monkeypatch.setattr("sys.argv", ["lushi", command, "--mode", mode])
    cli.main()
    assert calls == [(mode, observe)]


def test_cli_diagnose_constructs_only_read_only_driver(tmp_path, monkeypatch):
    import lushi.__main__ as cli
    flags = []
    class DiagnosticDriver:
        def __init__(self, *args, read_only=False): flags.append(read_only)
        def capture(self): return SimpleNamespace(save=lambda path: None)
        def rect(self): return (0, 0, 1920, 1080)
    monkeypatch.setattr("lushi.driver.WindowsDriver", DiagnosticDriver)
    monkeypatch.setattr("lushi.vision.Vision", lambda: SimpleNamespace(read=lambda frame: Scene([])))
    monkeypatch.setattr("lushi.config.DATA", tmp_path)
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: Config(backend="windows")))
    monkeypatch.setattr("sys.argv", ["lushi", "diagnose"])
    cli.main()
    assert flags == [True]
