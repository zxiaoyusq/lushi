"""Windows desktop adapter for the standalone app, with foreground and stop guards."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import threading
import time


class InputPaused(RuntimeError): pass
class PointOccluded(InputPaused): pass
class EmergencyStop(RuntimeError): pass
class CursorNotSettled(RuntimeError): pass


FOREGROUND_PAUSE = "炉石不在前台，已暂停输入。切回炉石可继续，按 F8 停止。"


def neutral_pointer(driver, *, cancel=False):
    """Clear a hover or selection at an unobstructed edge of the game board."""
    if callable(getattr(driver, "neutral", None)):
        driver.neutral(cancel=cancel)
        return
    points = ((.91, .70), (.09, .70)) if cancel else ((.92, .68), (.08, .68))
    for point in points:
        try:
            if cancel:
                driver.click(point, right=True)
            else:
                driver.move(point)
            return
        except PointOccluded:
            if point == points[-1]:
                raise


class MouseInput(C.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD),
                ("dwFlags", W.DWORD), ("time", W.DWORD), ("dwExtraInfo", C.c_size_t)]


class KeyInput(C.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", C.c_size_t)]


class InputUnion(C.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeyInput)]


class Input(C.Structure):
    _fields_ = [("type", W.DWORD), ("data", InputUnion)]


class DesktopDriver:
    def _authorize_input(self):
        if getattr(self, "read_only", False):
            raise InputPaused("只读诊断模式不允许鼠标或键盘输入")
        check = getattr(self, "authorization_check", None)
        if not callable(check):
            from .licensing import LicenseError
            raise LicenseError("自动输入需要有效授权，请先激活。", "LICENSE_REQUIRED")
        check()

    def absolute(self, point):
        px, py = point
        if not (0.01 <= px <= .99 and .01 <= py <= .99):
            raise ValueError(f"坐标超出游戏范围：{point}")
        x, y, w, h = self.rect()
        return x + int(px*w), y + int(py*h)


class WindowsDriver(DesktopDriver):
    def __init__(self, stop_event: threading.Event, install_dir: str, *, read_only=False):
        if os.name != "nt":
            raise RuntimeError("实机执行仅支持 Windows")
        self.stop_event = stop_event
        self.install_dir = Path(install_dir)
        self.read_only = bool(read_only)
        self.authorization_check = None
        if not self.read_only:
            from .licensing import LicenseManager
            self.authorization_check = LicenseManager().require_valid
        self.user32 = C.WinDLL("user32", use_last_error=True)
        self.kernel32 = C.WinDLL("kernel32", use_last_error=True)
        u, k = self.user32, self.kernel32
        try: u.SetProcessDpiAwarenessContext(C.c_void_p(-4))
        except AttributeError: u.SetProcessDPIAware()
        try:
            u.SetThreadDpiAwarenessContext.argtypes = [C.c_void_p]
            u.SetThreadDpiAwarenessContext.restype = C.c_void_p
            u.SetThreadDpiAwarenessContext(C.c_void_p(-4))
        except AttributeError:
            pass
        u.GetForegroundWindow.restype = W.HWND
        u.WindowFromPoint.argtypes = [W.POINT]
        u.WindowFromPoint.restype = W.HWND
        u.GetAncestor.argtypes = [W.HWND, W.UINT]
        u.GetAncestor.restype = W.HWND
        u.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
        u.GetClientRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
        u.ClientToScreen.argtypes = [W.HWND, C.POINTER(W.POINT)]
        u.GetPhysicalCursorPos.argtypes = [C.POINTER(W.POINT)]
        u.GetPhysicalCursorPos.restype = W.BOOL
        u.IsWindow.argtypes = [W.HWND]
        u.IsIconic.argtypes = [W.HWND]
        u.IsWindowVisible.argtypes = [W.HWND]
        u.SetForegroundWindow.argtypes = [W.HWND]
        u.ShowWindow.argtypes = [W.HWND, C.c_int]
        u.SendInput.argtypes = [W.UINT, C.POINTER(Input), C.c_int]
        u.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, C.c_int]
        k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        k.OpenProcess.restype = W.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
        k.CloseHandle.argtypes = [W.HANDLE]
        self.hwnd = self.find_window()
        self.user32.GetAsyncKeyState(0x77)  # Discard a keypress left over from an earlier run.

    def find_window(self):
        windows = []
        callback_type = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def visit(hwnd, _):
            if not self.user32.IsWindowVisible(hwnd): return True
            pid = W.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, C.byref(pid))
            process = self.kernel32.OpenProcess(0x1000, False, pid.value)
            if not process: return True
            try:
                size, path = W.DWORD(32768), C.create_unicode_buffer(32768)
                if self.kernel32.QueryFullProcessImageNameW(process, 0, path, C.byref(size)):
                    if Path(path.value).name.lower() == "hearthstone.exe" and Path(path.value).parent == self.install_dir:
                        rect = W.RECT()
                        self.user32.GetClientRect(hwnd, C.byref(rect))
                        if rect.right > 600 and rect.bottom > 400: windows.append(hwnd)
            finally: self.kernel32.CloseHandle(process)
            return True
        callback = callback_type(visit)
        self.user32.EnumWindows(callback, 0)
        if len(windows) != 1:
            raise RuntimeError(f"需要一个可用炉石窗口，当前找到 {len(windows)} 个；请先启动并登录游戏")
        return windows[0]

    def stopped(self):
        if self.stop_event.is_set() or self.user32.GetAsyncKeyState(0x77) & 0x8001:
            self.stop_event.set()
            raise EmergencyStop("F8 / 停止指令")

    def foreground(self):
        return self.user32.GetForegroundWindow() == self.hwnd and not self.user32.IsIconic(self.hwnd)

    def guard(self, point=None, *, input=True):
        self.stopped()
        if input:
            self._authorize_input()
        if not self.user32.IsWindow(self.hwnd): raise EmergencyStop("炉石窗口已关闭")
        if not self.foreground(): raise InputPaused(FOREGROUND_PAUSE)
        if point:
            top = self.user32.WindowFromPoint(W.POINT(*point))
            if self.user32.GetAncestor(top, 2) != self.hwnd:
                raise PointOccluded("目标位置被其他窗口遮挡，已暂停输入")

    def activate(self):
        self.stopped()
        self._authorize_input()
        if not self.user32.IsWindow(self.hwnd): raise EmergencyStop("炉石窗口已关闭")
        self.user32.ShowWindow(self.hwnd, 9)
        self.user32.SetForegroundWindow(self.hwnd)
        time.sleep(.25)

    def rect(self):
        rect, origin = W.RECT(), W.POINT()
        if not self.user32.GetClientRect(self.hwnd, C.byref(rect)):
            raise EmergencyStop("无法读取炉石窗口")
        self.user32.ClientToScreen(self.hwnd, C.byref(origin))
        return origin.x, origin.y, rect.right, rect.bottom

    def capture(self):
        from .window_capture import capture_client
        if self.read_only:
            self.stopped()
            if not self.user32.IsWindow(self.hwnd):
                raise EmergencyStop("炉石窗口已关闭")
            if self.user32.IsIconic(self.hwnd):
                raise InputPaused("炉石已最小化，无法确认当前游戏画面")
        else:
            self.guard(input=False)
        _, _, width, height = self.rect()
        frame = capture_client(self.hwnd, width, height)
        if not self.read_only:
            self.guard(input=False)
        return frame

    def _mouse(self, flags):
        # Release is always allowed after a successful down, including expiry,
        # F8, or focus loss during a drag. All other injected input is gated.
        releases = {0x0004: 0x0002, 0x0010: 0x0008, 0x0040: 0x0020, 0x0100: 0x0080}
        pressed = getattr(self, "_pressed_mouse", set())
        if flags not in releases or releases[flags] not in pressed:
            self.guard()
        value = Input(type=0, data=InputUnion(mi=MouseInput(0, 0, 0, flags, 0, 0)))
        if self.user32.SendInput(1, C.byref(value), C.sizeof(Input)) != 1:
            raise RuntimeError("Windows 拒绝鼠标输入；请让游戏与工具以相同权限运行")
        if flags in releases:
            pressed.discard(releases[flags])
        elif flags in releases.values():
            pressed.add(flags)
        self._pressed_mouse = pressed

    def _move(self, target):
        # Unity uses the input event's coordinates; SetCursorPos alone can leave its hit-test stale.
        self.guard(target)
        u = self.user32
        left, top = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
        width, height = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
        dx = round((target[0]-left)*65535/max(1, width-1))
        dy = round((target[1]-top)*65535/max(1, height-1))
        value = Input(type=0, data=InputUnion(mi=MouseInput(dx, dy, 0, 0xC001, 0, 0)))
        if u.SendInput(1, C.byref(value), C.sizeof(Input)) != 1:
            raise RuntimeError("无法移动鼠标")
        self._confirm_cursor(target)

    def _confirm_cursor(self, target):
        # SendInput only acknowledges queuing. Never press at the old cursor
        # position when an accepted movement has not reached its destination.
        deadline = time.monotonic() + .3
        while True:
            self.guard(target)
            cursor = W.POINT()
            if not self.user32.GetPhysicalCursorPos(C.byref(cursor)):
                raise RuntimeError("无法确认鼠标位置，已停止输入")
            actual = (cursor.x, cursor.y)
            if max(abs(actual[0]-target[0]), abs(actual[1]-target[1])) <= 2:
                return
            if time.monotonic() >= deadline:
                raise CursorNotSettled(f"鼠标未到达目标位置（目标 {target}，实际 {actual}）")
            time.sleep(.01)

    def _prepare_press(self, target, settle_delay):
        # A transient cursor displacement may happen during hover. Reposition
        # at most twice, and always require a fresh settled position before down.
        for attempt in range(3):
            try:
                self._move(target)
                time.sleep(settle_delay)
                self._confirm_cursor(target)
                return
            except CursorNotSettled:
                if attempt == 2:
                    raise

    def move(self, point):
        target = self.absolute(point)
        self.guard(target)
        self._move(target)

    def click(self, point, right=False):
        target = self.absolute(point)
        self.guard(target)
        self._prepare_press(target, .18)
        self._mouse(0x0008 if right else 0x0002)
        try: time.sleep(.10)
        finally: self._mouse(0x0010 if right else 0x0004)
        # Let Unity consume the release at this point before moving to the next target.
        time.sleep(.18)

    def drag(self, start, end, duration=.5):
        a, b = self.absolute(start), self.absolute(end)
        self.guard(a)
        self._prepare_press(a, .12)
        self._mouse(0x0002)
        try:
            for step in range(1, 19):
                t = step / 18
                pos = (int(a[0]+(b[0]-a[0])*t), int(a[1]+(b[1]-a[1])*t))
                self.guard(pos)
                self._move(pos)
                time.sleep(duration/18)
        finally:
            self._mouse(0x0004)
            time.sleep(.18)

    def escape(self):
        self.guard()
        value = Input(type=1, data=InputUnion(ki=KeyInput(0x1B, 0, 0, 0, 0)))
        if self.user32.SendInput(1, C.byref(value), C.sizeof(Input)) != 1:
            raise RuntimeError("Windows 拒绝键盘输入")
        try:
            time.sleep(.04)
        finally:
            release = Input(type=1, data=InputUnion(ki=KeyInput(0x1B, 0, 2, 0, 0)))
            self.user32.SendInput(1, C.byref(release), C.sizeof(Input))


class Layout:
    """Board slots use game aspect ratio and actual visible entity ordering."""
    def __init__(self, config, driver):
        self.config, self.driver = config, driver

    def anchor(self, name):
        if getattr(self.config, "backend", "windows") == "mumu":
            if name == "mode_menu": return (.735, .048)
            if name == "next_decks": return (.587, .483)
        return tuple(self.config.points[name])

    def row(self, index, count, y, spacing=.075, center=.5):
        _, _, w, h = self.driver.rect()
        scale = min(1.2, (h/w)/(9/16))
        return (center+(index-(count-1)/2)*spacing*scale, y)

    def entity(self, state, eid):
        e = state.entity(eid)
        friendly = e.controller == state.local_id
        if e.zone == "HAND":
            hand = state.group(state.local_id, "HAND")
            index = next(i for i, item in enumerate(hand) if item.id == eid)
            n = len(hand)
            # Hand fans compress as more cards arrive; use lower middle of the exposed strip.
            spacing = min(.054, .31/max(1, n-1))
            cx, cy = self.anchor("hand_center")
            point = self.row(index, n, cy, spacing, cx)
            return point
        if e.kind == "HERO": return self.anchor("hero_friendly" if friendly else "hero_enemy")
        if e.kind == "HERO_POWER" and friendly: return self.anchor("hero_power")
        if e.zone == "PLAY" and e.kind in ("MINION", "LOCATION"):
            board = [c for c in state.group(e.controller, "PLAY") if c.kind in ("MINION", "LOCATION")]
            index = next(i for i, item in enumerate(board) if item.id == eid)
            cx, cy = self.anchor("board_friendly" if friendly else "board_enemy")
            return self.row(index, len(board), cy, .075, cx)
        raise ValueError(f"不支持的实体位置：{e.name or e.card_id} {e.kind}/{e.zone}")

    def minion_placement(self, state, source_id):
        """Choose the unambiguous gap beyond the existing rightmost board slot."""
        source = state.entity(source_id)
        board = [e for e in state.group(state.local_id, "PLAY") if e.kind in ("MINION", "LOCATION")]
        if (source.controller != state.local_id or source.zone != "HAND" or source.kind != "MINION"
                or len(board) >= 7 or [e.num("ZONE_POSITION") for e in board] != list(range(1, len(board)+1))):
            raise ValueError("无法确定随从的本方插入队列")
        cx, cy = self.anchor("board_friendly")
        point = self.row(len(board), len(board), cy, .075, cx) if board else (cx, cy)
        if not .18 <= point[0] <= .82:
            raise ValueError("随从最右插入点超出战场范围")
        return point, len(board), tuple(e.id for e in board)

    def entity_after_insertion(self, state, eid, source_id, position):
        """Coordinate-only provisional queue; never mutate authoritative tags."""
        source, target = state.entity(source_id), state.entity(eid)
        board = [e.id for e in state.group(state.local_id, "PLAY") if e.kind in ("MINION", "LOCATION")]
        if (source.zone != "HAND" or source.kind != "MINION" or source.controller != state.local_id
                or source_id in board or target.controller != state.local_id or eid not in board
                or len(board) >= 7 or not 0 <= position <= len(board)):
            raise ValueError("无法确定放置后的友方目标位置")
        board.insert(position, source_id)
        cx, cy = self.anchor("board_friendly")
        return self.row(board.index(eid), len(board), cy, .075, cx)

    def choice(self, index, count, mulligan=False):
        return self.row(index, count, .48, .145 if count <= 4 else .12)
