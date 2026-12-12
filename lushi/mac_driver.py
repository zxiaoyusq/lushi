"""Control the selected native Hearthstone.app through macOS window services."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from PIL import Image

from .driver import CursorNotSettled, DesktopDriver, EmergencyStop, FOREGROUND_PAUSE, InputPaused, PointOccluded


def _frame(info):
    bounds = info["kCGWindowBounds"]
    return tuple(round(bounds[key]) for key in ("X", "Y", "Width", "Height"))


def _contains(rect, point):
    x, y, w, h = rect
    return x <= point[0] < x + w and y <= point[1] < y + h


def _crop_client(image, frame, client):
    # Quartz uses display points. screencapture returns backing pixels, including
    # on Retina or on an external display to the left of the main monitor.
    x, y, w, h = frame
    cx, cy, cw, ch = client
    sx, sy = image.width / w, image.height / h
    if abs(sx - sy) * min(w, h) > 2:
        raise InputPaused("炉石窗口尺寸在截图时发生变化，请等窗口稳定")
    box = (round((cx-x)*sx), round((cy-y)*sy),
           round((cx+cw-x)*sx), round((cy+ch-y)*sy))
    return image.crop(box).convert("RGB")


def _capture_window(window_id):
    # A window-only image excludes other apps. -o omits the drop shadow, so
    # the image edges correspond to kCGWindowBounds.
    with tempfile.TemporaryDirectory(prefix="lushi-window-") as directory:
        output = Path(directory) / "frame.png"
        try:
            subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-l", str(window_id),
                            "-t", "png", str(output)], check=True, capture_output=True, timeout=5)
            with Image.open(output) as image:
                return image.convert("RGB")
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError("macOS 无法截取炉石窗口，请确认游戏可见，且工具有屏幕录制权限") from error


def mac_frameworks():
    try:
        import AppKit
        import Quartz
    except ImportError as error:
        raise RuntimeError("缺少 macOS 窗口依赖。请用启动工具的 Python 安装 requirements-macos.txt") from error
    return AppKit, Quartz


MAC_PERMISSIONS = {
    "screen_capture": ("屏幕录制", "ScreenCapture", "ScreenCapture"),
    "accessibility": ("辅助功能", "PostEvent", "Accessibility"),
    "input_monitoring": ("输入监控", "ListenEvent", "ListenEvent"),
}


def mac_permissions(*, read_only=False, quartz=None):
    """Check the actual launching process, without opening any system dialogs."""
    q = quartz if quartz is not None else mac_frameworks()[1]
    return {key: bool(getattr(q, f"CGPreflight{api}Access")())
            for key, (_, api, _) in MAC_PERMISSIONS.items()
            if not read_only or key == "screen_capture"}


def request_mac_permission(key):
    """Ask macOS about just the selected permission. Only the user can grant it."""
    kit, q = mac_frameworks()
    label, api, pane = MAC_PERMISSIONS[key]
    if getattr(q, f"CGPreflight{api}Access")():
        return
    if not getattr(q, f"CGRequest{api}Access")():
        url = kit.NSURL.URLWithString_(f"x-apple.systempreferences:com.apple.preference.security?Privacy_{pane}")
        if not kit.NSWorkspace.sharedWorkspace().openURL_(url):
            raise RuntimeError(f"请打开「系统设置 → 隐私与安全性 → {label}」")


def mac_permission_issue(permissions):
    missing = [MAC_PERMISSIONS[key][0] for key, allowed in permissions.items() if not allowed]
    if not missing:
        return ""
    return "请在「系统设置 → 隐私与安全性」为当前程序开启" + "、".join(missing) + "。"


class MacDriver(DesktopDriver):
    def __init__(self, stop_event, install_dir, *, read_only=False):
        if sys.platform != "darwin":
            raise RuntimeError("macOS 原生客户端模式需要在 Mac 上运行")
        from .config import mac_install_root

        self.kit, self.q = mac_frameworks()
        self.stop_event, self.read_only = stop_event, read_only
        self.bundle = (mac_install_root(install_dir) / "Hearthstone.app").resolve()
        self.authorization_check = None
        self._captured_rect = None
        self._close = threading.Event()
        self._watchdog = None
        permissions = mac_permissions(read_only=read_only, quartz=self.q)
        for key, allowed in permissions.items():
            if not allowed:
                api = MAC_PERMISSIONS[key][1]
                permissions[key] = bool(getattr(self.q, f"CGRequest{api}Access")())
                if not permissions[key]:
                    raise RuntimeError(mac_permission_issue(permissions))
        self._listen_allowed = self.q.CGPreflightListenEventAccess() if read_only else permissions["input_monitoring"]
        if not read_only:
            from .licensing import LicenseManager
            self.authorization_check = LicenseManager().require_valid
            # Tk already owns NSApplication. The standalone CLI needs one for AppKit hit testing.
            if threading.current_thread() is threading.main_thread():
                self.kit.NSApplication.sharedApplication()
        self.app, self.window_id = self._find_window()
        self.pid = self.app.processIdentifier()
        if not read_only:
            self._watchdog = threading.Thread(target=self._watch_stop_key, name="炉石 F8", daemon=True)
            self._watchdog.start()

    def _windows(self):
        flags = self.q.kCGWindowListOptionOnScreenOnly | self.q.kCGWindowListExcludeDesktopElements
        return self.q.CGWindowListCopyWindowInfo(flags, self.q.kCGNullWindowID) or ()

    def _find_window(self):
        apps = {}
        for app in self.kit.NSWorkspace.sharedWorkspace().runningApplications():
            url = app.bundleURL()
            if url and Path(str(url.path())).resolve() == self.bundle:
                apps[app.processIdentifier()] = app
        candidates = []
        for info in self._windows():
            pid = info["kCGWindowOwnerPID"]
            if pid in apps and info.get("kCGWindowAlpha", 1) > 0:
                _, _, w, h = _frame(info)
                if w >= 600 and h >= 400:
                    candidates.append((apps[pid], info["kCGWindowNumber"]))
        if len(candidates) != 1:
            raise RuntimeError(f"所选 Hearthstone.app 有 {len(candidates)} 个可用游戏窗口，请启动游戏并显示一个游戏窗口")
        return candidates[0]

    def _window(self, windows):
        for info in windows:
            if info["kCGWindowNumber"] == self.window_id and info["kCGWindowOwnerPID"] == self.pid:
                return info
        if self.app.isTerminated():
            raise EmergencyStop("炉石已退出")
        raise InputPaused("炉石窗口不可见，请显示游戏并切回其桌面空间")

    def _geometry(self, info):
        frame = _frame(info)
        x, y, w, h = frame
        status, displays, _ = self.q.CGGetActiveDisplayList(64, None, None)
        if status:
            raise InputPaused("无法读取 Mac 显示器尺寸")
        for display in displays:
            bounds = self.q.CGDisplayBounds(display)
            if frame == (bounds.origin.x, bounds.origin.y, bounds.size.width, bounds.size.height):
                return frame, frame
        # Unity's ordinary macOS player uses an AppKit titled window. Convert
        # AppKit's bottom-up content rect to the WindowServer's top-down space.
        content = self.kit.NSWindow.contentRectForFrameRect_styleMask_(
            ((0, 0), (w, h)), self.kit.NSWindowStyleMaskTitled)
        dx, dy = content.origin.x, content.origin.y
        cw, ch = content.size.width, content.size.height
        return frame, (round(x+dx), round(y+h-dy-ch), round(cw), round(ch))

    def rect(self):
        return self._geometry(self._window(self._windows()))[1]

    def _stop_key_down(self):
        return self._listen_allowed and self.q.CGEventSourceKeyState(self.q.kCGEventSourceStateHIDSystemState, 100)  # kVK_F8

    def _watch_stop_key(self):
        # OCR can occupy the engine thread for longer than a key press.
        while not self._close.wait(.025) and not self.stop_event.is_set():
            if self._stop_key_down():
                self.stop_event.set()
                return

    def stopped(self):
        if self.stop_event.is_set() or self._stop_key_down():
            self.stop_event.set()
            raise EmergencyStop("F8 / 停止指令")

    def close(self):
        self._close.set()
        if self._watchdog:
            self._watchdog.join(timeout=.25)

    def foreground(self):
        active = self.kit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return bool(active and active.processIdentifier() == self.pid)

    def activate(self):
        self.stopped()
        self._authorize_input()
        if self.app.isTerminated():
            raise EmergencyStop("炉石已退出")
        self.app.activateWithOptions_(self.kit.NSApplicationActivateIgnoringOtherApps)
        time.sleep(.25)

    def guard(self, point=None, *, input=True):
        self.stopped()
        if input:
            self._authorize_input()
        if not self.foreground():
            raise InputPaused(FOREGROUND_PAUSE)
        windows = self._windows()
        current = self._window(windows)
        if point is None:
            return
        _, client = self._geometry(current)
        if self._captured_rect is not None and self._captured_rect != client:
            raise InputPaused("游戏窗口已移动或缩放，请等待重新识别")
        if not _contains(client, point):
            raise PointOccluded("目标位置已移出炉石游戏区域")
        for info in windows:  # WindowServer includes transparent, click-through overlays.
            if info["kCGWindowNumber"] == self.window_id:
                return
            if info.get("kCGWindowAlpha", 1) > 0 and _contains(_frame(info), point):
                if self._point_hits_game(point):
                    return
                raise PointOccluded("目标位置被其他窗口遮挡，已暂停输入")

    def _point_hits_game(self, point):
        # Convert the Quartz global point using the primary display even for
        # windows on a secondary monitor. Never guess from an overlay's name.
        hit_test = getattr(self.kit.NSWindow, "windowNumberAtPoint_belowWindowWithWindowNumber_", None)
        if not hit_test:
            return False
        height = self.q.CGDisplayBounds(self.q.CGMainDisplayID()).size.height
        return hit_test((point[0], height - point[1]), 0) == self.window_id

    def capture(self):
        if self.read_only:
            self.stopped()
        else:
            self.guard(input=False)
        frame, client = self._geometry(self._window(self._windows()))
        image = _capture_window(self.window_id)
        if not self.read_only:
            self.guard(input=False)
        if self.rect() != client:
            raise InputPaused("游戏窗口已移动或缩放，请等待重新识别")
        result = _crop_client(image, frame, client)
        self._captured_rect = client
        return result

    def _mouse(self, kind, pos, right=False):
        button = self.q.kCGMouseButtonRight if right else self.q.kCGMouseButtonLeft
        event = self.q.CGEventCreateMouseEvent(None, kind, pos, button)
        if event is None:
            raise RuntimeError("macOS 无法创建鼠标事件")
        self.q.CGEventPost(self.q.kCGHIDEventTap, event)

    def _cursor(self):
        event = self.q.CGEventCreate(None)
        if event is None:
            raise RuntimeError("macOS 无法读取鼠标位置")
        point = self.q.CGEventGetLocation(event)
        return point.x, point.y

    def _cursor_at(self, pos):
        x, y = self._cursor()
        return max(abs(x-pos[0]), abs(y-pos[1])) <= 2

    def _settle(self, pos):
        self.guard(pos)
        self._mouse(self.q.kCGEventMouseMoved, pos)
        deadline = time.monotonic() + .3
        while True:
            self.guard(pos)
            if self._cursor_at(pos):
                return
            if time.monotonic() >= deadline:
                raise CursorNotSettled("鼠标未到达炉石内的目标位置")
            time.sleep(.01)

    def move(self, point):
        self._settle(self.absolute(point))

    def click(self, point, right=False):
        pos = self.absolute(point)
        self._settle(pos)
        time.sleep(.12)
        self.guard(pos)
        if not self._cursor_at(pos):
            raise InputPaused("点击前鼠标已移开，已暂停输入")
        down = self.q.kCGEventRightMouseDown if right else self.q.kCGEventLeftMouseDown
        up = self.q.kCGEventRightMouseUp if right else self.q.kCGEventLeftMouseUp
        self._mouse(down, pos, right)
        try:
            time.sleep(.10)
        finally:
            self._mouse(up, pos, right)
        time.sleep(.18)

    def drag(self, start, end, duration=.5):
        a, b = self.absolute(start), self.absolute(end)
        self._settle(a)
        self.guard(a)
        self._mouse(self.q.kCGEventLeftMouseDown, a)
        last = a
        try:
            for step in range(1, 19):
                t = step/18
                pos = (round(a[0]+(b[0]-a[0])*t), round(a[1]+(b[1]-a[1])*t))
                self.guard(pos)
                self._mouse(self.q.kCGEventLeftMouseDragged, pos)
                last = pos
                time.sleep(duration/18)
        finally:
            self._mouse(self.q.kCGEventLeftMouseUp, last)
        time.sleep(.18)

    def escape(self):
        self.guard()
        q = self.q
        down = q.CGEventCreateKeyboardEvent(None, 53, True)  # kVK_Escape
        up = q.CGEventCreateKeyboardEvent(None, 53, False)
        if down is None or up is None:
            raise RuntimeError("macOS 无法创建键盘事件")
        q.CGEventPost(q.kCGHIDEventTap, down)
        try:
            time.sleep(.04)
        finally:
            q.CGEventPost(q.kCGHIDEventTap, up)
