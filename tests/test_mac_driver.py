from pathlib import Path
from types import SimpleNamespace as NS
import sys
import threading

from PIL import Image
import pytest

from lushi.driver import EmergencyStop, InputPaused, PointOccluded
from lushi.mac_driver import MacDriver, _capture_window, _crop_client


def window(wid=8, pid=12, bounds=(-1000, 20, 1000, 624)):
    return {"kCGWindowNumber": wid, "kCGWindowOwnerPID": pid,
            "kCGWindowBounds": dict(zip(("X", "Y", "Width", "Height"), bounds))}


def rectangle(x, y, w, h):
    return NS(origin=NS(x=x, y=y), size=NS(width=w, height=h))


@pytest.fixture
def driver(monkeypatch):
    d = object.__new__(MacDriver)
    d.windows = [window()]
    d._windows = lambda: d.windows
    d.app = NS(isTerminated=lambda: False)
    d.pid, d.window_id = 12, 8
    d.stop_event = threading.Event()
    d._close = threading.Event()
    d._captured_rect = None
    d._stop_key_down = lambda: False
    d.read_only = False
    d.authorization_check = lambda: None
    d.foreground = lambda: True
    d.q = NS(CGGetActiveDisplayList=lambda *_: (0, [1], 1),
             CGDisplayBounds=lambda _: rectangle(0, 0, 1920, 1080),
             kCGEventMouseMoved=0, kCGEventLeftMouseDown=1, kCGEventLeftMouseUp=2,
             kCGEventLeftMouseDragged=3, kCGEventRightMouseDown=4, kCGEventRightMouseUp=5)
    d.kit = NS(NSWindow=NS(contentRectForFrameRect_styleMask_=lambda *_: rectangle(0, 0, 1000, 600)),
               NSWindowStyleMaskTitled=1)
    d.events = []
    d._mouse = lambda kind, pos, right=False: d.events.append((kind, pos, right))
    d._cursor = lambda: d.events[-1][1]
    monkeypatch.setattr("lushi.mac_driver.time.sleep", lambda _: None)
    return d


@pytest.mark.parametrize("scale", (1, 2))
def test_window_capture_and_click_share_retina_geometry(driver, monkeypatch, scale):
    image = Image.new("RGB", (1000*scale, 624*scale), "blue")
    image.paste("red", (0, 0, 1000*scale, 24*scale))
    monkeypatch.setattr("lushi.mac_driver._capture_window", lambda wid: image)
    frame = driver.capture()
    assert frame.size == (1000*scale, 600*scale) and frame.getpixel((0, 0)) == (0, 0, 255)
    driver.click((.5, .5))
    assert driver.events == [(kind, (-500, 344), False) for kind in (0, 1, 2)]
    driver.click((.5, .5), right=True)
    assert driver.events[-2:] == [(4, (-500, 344), True), (5, (-500, 344), True)]


def test_fullscreen_uses_whole_display(driver):
    driver.windows = [window(bounds=(0, 0, 1920, 1080))]
    assert driver.rect() == (0, 0, 1920, 1080)


def test_only_selected_running_bundle_matches(driver, tmp_path):
    driver.bundle = tmp_path / "copies" / "Hearthstone.app"
    def app(pid, path):
        return NS(bundleURL=lambda: NS(path=lambda: str(path)), processIdentifier=lambda: pid)
    chosen = app(12, driver.bundle)
    apps = [app(99, tmp_path / "Hearthstone.app"), chosen]
    driver.kit.NSWorkspace = NS(sharedWorkspace=lambda: NS(runningApplications=lambda: apps))
    driver.windows.insert(0, window(9, 99))
    assert driver._find_window() == (chosen, 8)
    driver.windows.append(window(10, 12))
    with pytest.raises(RuntimeError, match="2 个"):
        driver._find_window()


def test_moved_window_or_occlusion_pauses_input(driver):
    driver._captured_rect = driver.rect()
    driver.windows.insert(0, window(9, 99, (-900, 44, 900, 600)))
    with pytest.raises(PointOccluded):
        driver.click((.5, .5))
    driver.windows = [window(bounds=(-900, 20, 1000, 624))]
    with pytest.raises(InputPaused, match="移动"):
        driver.click((.5, .5))
    assert driver.events == []


@pytest.mark.parametrize("hit", [0, 8, 9])
def test_full_display_overlay_requires_positive_game_hit(driver, hit):
    driver.windows.insert(0, window(9, 99, (-1920, 0, 1920, 1080)))
    driver.q.CGMainDisplayID = lambda: 1
    def target(point, below):
        assert point == (-500, 736) and below == 0
        return hit
    driver.kit.NSWindow.windowNumberAtPoint_belowWindowWithWindowNumber_ = target
    if hit == driver.window_id:
        driver.click((.5, .5))
        assert [e[0] for e in driver.events] == [0, 1, 2]
    else:
        with pytest.raises(PointOccluded):
            driver.click((.5, .5))
        assert not driver.events


def test_mouse_moved_during_hover_never_sends_button_down(driver):
    readings = iter([(-500, 344), (-482, 344)])
    driver._cursor = lambda: next(readings)
    with pytest.raises(InputPaused, match="鼠标已移开"):
        driver.click((.5, .5))
    assert driver.events == [(driver.q.kCGEventMouseMoved, (-500, 344), False)]


def test_permission_check_lists_missing_items_without_requesting_them(monkeypatch):
    import lushi.mac_driver as mac

    requested = []
    q = NS(CGPreflightScreenCaptureAccess=lambda: True,
           CGPreflightPostEventAccess=lambda: False,
           CGPreflightListenEventAccess=lambda: False,
           CGRequestPostEventAccess=lambda: requested.append("post") or True)
    monkeypatch.setattr(mac, "mac_frameworks", lambda: (None, q))
    result = mac.mac_permissions()
    assert result == {"screen_capture": True, "accessibility": False, "input_monitoring": False}
    issue = mac.mac_permission_issue(result)
    assert "辅助功能" in issue and "输入监控" in issue and "屏幕录制" not in issue
    assert mac.mac_permissions(read_only=True) == {"screen_capture": True}
    mac.request_mac_permission("screen_capture")
    assert not requested
    mac.request_mac_permission("accessibility")
    assert requested == ["post"]


def test_permission_denied_opens_only_corresponding_pane(monkeypatch):
    import lushi.mac_driver as mac

    urls = []
    q = NS(CGPreflightListenEventAccess=lambda: False, CGRequestListenEventAccess=lambda: False)
    kit = NS(NSURL=NS(URLWithString_=str),
             NSWorkspace=NS(sharedWorkspace=lambda: NS(openURL_=lambda url: urls.append(url) or True)))
    monkeypatch.setattr(mac, "mac_frameworks", lambda: (kit, q))
    mac.request_mac_permission("input_monitoring")
    assert urls == ["x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"]


def test_read_only_can_capture_background_and_cannot_activate_or_input(driver, monkeypatch):
    driver.read_only = True
    driver.foreground = lambda: False
    monkeypatch.setattr("lushi.mac_driver._capture_window", lambda _: Image.new("RGB", (1000, 624)))
    assert driver.capture().size == (1000, 600)
    for method in (driver.activate, lambda: driver.move((.5, .5)), driver.escape):
        with pytest.raises(InputPaused, match="只读"):
            method()
    assert driver.events == []


def test_revoked_license_and_foreground_loss_block_actions(driver):
    from lushi.licensing import LicenseError
    def expired():
        raise LicenseError("授权过期", "EXPIRED")
    driver.authorization_check = expired
    with pytest.raises(LicenseError):
        driver.click((.5, .5))
    driver.authorization_check = lambda: None
    driver.foreground = lambda: False
    with pytest.raises(InputPaused, match="前台"):
        driver.drag((.3, .3), (.7, .7))
    assert driver.events == []


def test_drag_releases_once_at_last_accepted_point_when_stopped(driver):
    original = driver._mouse
    def stop_after_first_motion(kind, pos, right=False):
        original(kind, pos, right)
        if kind == driver.q.kCGEventLeftMouseDragged:
            driver.stop_event.set()
    driver._mouse = stop_after_first_motion
    with pytest.raises(EmergencyStop):
        driver.drag((.2, .2), (.8, .8))
    assert [kind for kind, _, _ in driver.events] == [0, 1, 3, 2]
    assert driver.events[-1][1] == driver.events[-2][1]


def test_focus_loss_during_drag_releases_without_moving_to_target(driver):
    original = driver._mouse
    def switch_app(kind, pos, right=False):
        original(kind, pos, right)
        if kind == driver.q.kCGEventLeftMouseDown:
            driver.foreground = lambda: False
    driver._mouse = switch_app
    with pytest.raises(InputPaused, match="前台"):
        driver.drag((.2, .2), (.8, .8))
    assert [kind for kind, _, _ in driver.events] == [0, 1, 2]
    assert driver.events[-1][1] == driver.events[-2][1]


def test_observer_requires_only_screen_access_and_play_checks_f8_access(monkeypatch, tmp_path):
    import lushi.mac_driver as mac
    calls = []
    q = NS(CGPreflightScreenCaptureAccess=lambda: True,
           CGPreflightListenEventAccess=lambda: False,
           CGRequestListenEventAccess=lambda: calls.append("listen"),
           CGPreflightPostEventAccess=lambda: calls.append("post") or True)
    monkeypatch.setitem(sys.modules, "Quartz", q)
    monkeypatch.setitem(sys.modules, "AppKit", NS())
    monkeypatch.setattr(mac, "sys", NS(platform="darwin"))
    monkeypatch.setattr(MacDriver, "_find_window", lambda d: (NS(processIdentifier=lambda: 31), 77))
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: NS(require_valid=lambda: None))
    observer = MacDriver(threading.Event(), tmp_path, read_only=True)
    observer.stopped()
    observer.close()
    assert calls == []
    with pytest.raises(RuntimeError, match="输入监控"):
        MacDriver(threading.Event(), tmp_path)
    assert calls == ["post", "listen"]


def test_f8_latches_until_engine_checks_again(driver):
    driver._stop_key_down = lambda: True
    driver._watch_stop_key()
    driver._stop_key_down = lambda: False
    with pytest.raises(EmergencyStop):
        driver.stopped()


def test_capture_commands_one_shadowless_window_and_removes_private_file(monkeypatch):
    files = []
    def run(args, **kwargs):
        assert args[:-1] == ["/usr/sbin/screencapture", "-x", "-o", "-l", "42", "-t", "png"]
        assert kwargs["check"] and kwargs["timeout"] > 0
        output = Path(args[-1])
        files.append(output)
        Image.new("RGB", (20, 20)).save(output)
    monkeypatch.setattr("lushi.mac_driver.subprocess.run", run)
    assert _capture_window(42).size == (20, 20)
    assert not files[0].exists()


def test_mismatched_capture_dimensions_are_rejected():
    with pytest.raises(InputPaused):
        _crop_client(Image.new("RGB", (800, 600)), (0, 0, 1000, 624), (0, 24, 1000, 600))
