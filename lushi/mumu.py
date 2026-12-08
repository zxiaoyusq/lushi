"""Connect to a running local MuMu instance and operate its Android game surface."""
from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
from io import BytesIO
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time

from .driver import EmergencyStop, InputPaused, WindowsDriver


HEARTHSTONE_PACKAGE = "com.blizzard.wtcg.hearthstone"
_BOOT_ID = "/proc/sys/kernel/random/boot_id"
_BOX = r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]"
_ADB_SERVER = ("-H", "127.0.0.1", "-P", "5037")

# Keep the cancellation in the same guest shell as DOWN. Its stdin closing,
# a signal or a lost host all end the hold, including when OCR never returns.
_GUEST_PREVIEW = '''
x=$1; y=$2
release() {
    if input touchscreen -d 0 motionevent CANCEL "$x" "$y"; then
        printf 'LUSHI_RELEASED\\n'
    else
        exit 78
    fi
}
trap release EXIT
trap 'exit 76' HUP INT TERM
input touchscreen -d 0 motionevent DOWN "$x" "$y" || exit 77
printf 'LUSHI_HELD\\n'
IFS= read -r -t 15 reply && [ "$reply" = CANCEL ] || exit 75
'''


def _text(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")


class _AdbTemporarilyUnavailable(RuntimeError):
    pass


def _run(program, args, *, data=None, timeout=10):
    try:
        result = subprocess.run([str(program), *args], input=data if data is not None else b"",
                                capture_output=True, timeout=timeout, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"MuMu {Path(program).name} 调用失败或超时，请检查模拟器连接") from exc
    if result.returncode:
        detail = _text(result.stderr).strip().splitlines()
        if result.returncode == 86 and detail[-1:] == ["LUSHI_MUMU_BOOT_CHANGED"]:
            raise EmergencyStop("MuMu 安卓实例已重启或变更，请重新连接")
        message = f"MuMu {Path(program).name} 调用失败（{result.returncode}）" + (f"：{detail[-1][:240]}" if detail else "")
        if (Path(program).stem.lower() == "adb" and detail and re.fullmatch(
                r"(?:adb(?:\.exe)?:\s*)?(?:error:\s*)?(?:closed|device offline|transport (?:is )?(?:closed|offline)|connection reset by peer)",
                detail[-1].strip(), re.IGNORECASE)):
            raise _AdbTemporarilyUnavailable(message)
        raise RuntimeError(message)
    return result.stdout


def _install_candidates():
    if os.name != "nt":
        return
    import winreg
    # The active manager may be a portable/non-default installation.
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        paths = _text(_run(powershell, ["-NoProfile", "-NonInteractive", "-Command",
                           "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
                           "(Get-Process -Name MuMuNxMain -ErrorAction SilentlyContinue).Path"], timeout=4))
        for path in paths.splitlines():
            if path.strip():
                yield Path(path.strip()).parent
    except RuntimeError:
        pass
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"
                with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as handle:
                    yield Path(winreg.QueryValueEx(handle, "InstallLocation")[0])
            except OSError:
                pass


def _tools(install_dir):
    candidates = [Path(install_dir)] if install_dir else _install_candidates()
    for base in candidates:
        if base.name.lower() == "mumumanager.exe":
            base = base.parent
        for directory in (base / "nx_main", base):
            manager, adb = directory / "MuMuManager.exe", directory / "adb.exe"
            if manager.is_file() and adb.is_file():
                return manager.resolve(), adb.resolve()
    raise RuntimeError("未找到 MuMuManager.exe 和配套 adb.exe，请打开 MuMu 12 或指定其安装目录")


@dataclass(frozen=True)
class MuMuInstance:
    index: int
    name: str
    serial: str
    created_timestamp: int


def _instances(manager):
    try:
        info = json.loads(_text(_run(manager, ["info", "-v", "all"])))
    except (ValueError, TypeError) as exc:
        raise RuntimeError("MuMu 管理器返回了无法读取的实例列表") from exc
    if not isinstance(info, dict):
        raise RuntimeError("MuMu 管理器返回了无法读取的实例列表")
    records = {str(info["index"]): info} if "index" in info else info
    result = []
    for key, record in records.items():
        if not isinstance(record, dict) or record.get("is_android_started") is not True:
            continue
        try:
            index = int(record["index"])
            port = int(record["adb_port"])
            host = record["adb_host_ip"]
            address = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
            if (index < 0 or str(index) != str(key) or not address.is_loopback or not 0 < port < 65536
                    or record.get("is_process_started") is False or record.get("error_code", 0) != 0):
                raise ValueError("invalid instance endpoint")
            serial = f"[{address}]:{port}" if address.version == 6 else f"{address}:{port}"
            created = int(record.get("created_timestamp", 0))
            if created < 0 or any(i.serial == serial for i in result):
                raise ValueError("ambiguous instance")
        except (KeyError, ValueError, TypeError) as exc:
            raise RuntimeError("MuMu 运行实例的编号或本机 ADB 地址无法核对，请检查设备管理器") from exc
        result.append(MuMuInstance(index, str(record.get("name") or f"MuMu {index}"), serial, created))
    return sorted(result, key=lambda item: item.index)


def list_running_instances(install_dir=""):
    manager, _ = _tools(install_dir)
    return _instances(manager)


def _select(instances, index):
    if index in (None, ""):
        if len(instances) == 1:
            return instances[0]
        if not instances:
            raise RuntimeError("未找到已启动的 MuMu 安卓实例，请先打开模拟器")
        raise RuntimeError("多个 MuMu 安卓实例正在运行，请选择目标实例编号")
    if isinstance(index, bool) or not re.fullmatch(r"[0-9]+", str(index)):
        raise ValueError("MuMu 实例编号必须是非负整数")
    for item in instances:
        if item.index == int(index):
            return item
    raise RuntimeError(f"MuMu 实例 {index} 未启动，请打开该实例或重新选择")


def _component_name(component):
    package, _, activity = component.partition("/")
    return package + "/" + (package + activity if activity.startswith(".") else activity)


@dataclass(frozen=True)
class _Focus:
    display: str
    token: str
    current: str
    activity: str


def _focus(dump):
    # Select display 0 explicitly, including when a second Android display exists.
    match = re.search(r"(?ms)^\s*Display: mDisplayId=0\b(.*?)(?=^\s*Display: mDisplayId=|^WINDOW MANAGER|\Z)", dump)
    display = match[1] if match else ""
    window = re.search(r"\bmCurrentFocus=Window\{([\da-fA-F]+) u0 ([\w.$]+/[\w.$]+)\}", display)
    activity = re.search(r"\bmFocusedApp=ActivityRecord\{[\da-fA-F]+ u0 ([\w.$]+/[\w.$]+)\b", display)
    return _Focus(display, window[1] if window else "", _component_name(window[2]) if window else "",
                  _component_name(activity[1]) if activity else "")


@dataclass(frozen=True)
class _Surface:
    token: str
    screen: tuple[int, int]
    bounds: tuple[int, int, int, int]

    @property
    def size(self):
        left, top, right, bottom = self.bounds
        return right - left, bottom - top

    def pixel(self, point):
        x, y = point
        if not (.01 <= x <= .99 and .01 <= y <= .99):
            raise ValueError(f"坐标超出 MuMu 游戏范围：{point}")
        width, height = self.size
        return self.bounds[0] + int(x * width), self.bounds[1] + int(y * height)


def _surface(dump, focus, component):
    if not focus.current or focus.current != component or focus.activity != component:
        raise InputPaused("MuMu 内的炉石游戏不在前台，请返回游戏并关闭系统弹窗")
    current = re.search(r"\bcur=(\d+)x(\d+)", focus.display)
    windows = re.search(rf"(?ms)^  Window #\d+ Window\{{{re.escape(focus.token)} u0 [^\n]+?\}}:"
                        r"(.*?)(?=^  Window #|^WINDOW MANAGER|\Z)", dump)
    frame = re.search(r"\bmFrame=" + _BOX, windows[1]) if windows else None
    if not (current and frame and re.search(r"\bmDisplayId=0\b", windows[1])):
        raise InputPaused("无法确认 MuMu 中炉石游戏窗口的边界，请切回游戏")
    width, height = map(int, current.groups())
    left, top, right, bottom = map(int, frame.groups())
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise InputPaused("MuMu 中的炉石窗口尚未稳定，请等待画面完成旋转")
    # Exclude visible Android bars in the same display coordinate space. An IME
    # or an overlapping floating bar means the game cannot receive safe input.
    for inset in re.finditer(r"InsetsSource type=ITYPE_(STATUS_BAR|NAVIGATION_BAR|IME) frame="
                             + _BOX + r" visible=true", focus.display):
        kind = inset[1]
        x0, y0, x1, y1 = map(int, inset.groups()[1:])
        if x1 <= left or right <= x0 or y1 <= top or bottom <= y0:
            continue
        if kind == "IME":
            raise InputPaused("MuMu 中的软键盘遮住游戏，请先收起键盘")
        if x0 <= left and right <= x1 and y0 <= top:
            top = y1
        elif x0 <= left and right <= x1 and y1 >= bottom:
            bottom = y0
        elif y0 <= top and bottom <= y1 and x0 <= left:
            left = x1
        elif y0 <= top and bottom <= y1 and x1 >= right:
            right = x0
        else:
            raise InputPaused("MuMu 中有系统浮层遮住游戏，请先将它收起")
    if right - left <= bottom - top or right - left < 640 or bottom - top < 360:
        raise InputPaused("请将 MuMu 中的炉石切换到至少 640×360 的横屏画面")
    return _Surface(focus.token, (width, height), (left, top, right, bottom))


class MuMuDevice:
    """A single, serial-bound ADB transport supplied by this MuMu installation."""

    package = HEARTHSTONE_PACKAGE

    def __init__(self, adb, instance):
        self.adb = Path(adb)
        self.instance = instance
        self.serial = instance.serial

    @classmethod
    def connect(cls, install_dir="", index=None):
        manager, adb = _tools(install_dir)
        instance = _select(_instances(manager), index)
        reply = _text(_run(adb, [*_ADB_SERVER, "connect", instance.serial])).strip()
        if reply not in (f"connected to {instance.serial}", f"already connected to {instance.serial}"):
            raise RuntimeError(f"无法连接 MuMu 实例 {instance.index} 的本机 ADB，请检查模拟器的 ADB 开关")
        device = cls(adb, instance)
        # A waking MuMu occasionally reports "device" before its first shell is
        # usable. Only repeat the read-only handshake on this selected instance.
        for attempt in range(3):
            try:
                device._read_identity()
                return device
            except _AdbTemporarilyUnavailable:
                if attempt == 2:
                    raise
                time.sleep(.25 * (attempt + 1))

    def _read_identity(self):
        state = _text(self._adb("get-state")).strip()
        if state == "offline":
            raise _AdbTemporarilyUnavailable(f"MuMu 实例 {self.instance.index} 的 ADB 当前离线")
        if state != "device":
            raise RuntimeError(f"MuMu 实例 {self.instance.index} 的 ADB 未就绪或未授权")
        self.boot_id = self.shell("cat", _BOOT_ID).strip()
        if not re.fullmatch(r"[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}", self.boot_id):
            raise RuntimeError("无法核对 MuMu 安卓实例的本次启动信息")
        resolved = self.shell("cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN",
                              "-c", "android.intent.category.LAUNCHER", "-p", self.package)
        app = re.search(r"(?m)^" + re.escape(self.package) + r"/[\w.$]+$", resolved.replace("\r", ""))
        if not app:
            raise RuntimeError(f"MuMu 实例 {self.instance.index} 中未找到已安装的炉石传说")
        self.component = _component_name(app[0])

    def _adb(self, *args, data=None, timeout=10):
        return _run(self.adb, [*_ADB_SERVER, "-s", self.serial, *args], data=data, timeout=timeout)

    def _command(self, args):
        command = shlex.join(str(arg) for arg in args)
        boot_id = getattr(self, "boot_id", None)
        if boot_id is None:  # First read during connect().
            return command
        return (f'if [ "$(cat {_BOOT_ID})" = {shlex.quote(boot_id)} ]; then {command}; '
                'else echo LUSHI_MUMU_BOOT_CHANGED >&2; (exit 86); fi')

    def shell_bytes(self, *args, data=None, timeout=10):
        # The Windows adb shipped with MuMu opens shell's stdin/stdout in text
        # mode even with -T (CRLF translation and 0x1A as EOF). Use ASCII on
        # this channel and retain the remote program's exit status via pipefail.
        command = self._command(args)
        prefix = "base64 -d | " if data is not None else ""
        result = self._adb("shell", "-T", f"set -o pipefail; {prefix}{command} | base64",
                           data=base64.b64encode(data) if data is not None else None, timeout=timeout)
        try:
            return base64.b64decode(b"".join(result.split()), validate=True)
        except binascii.Error as exc:
            raise RuntimeError("MuMu ADB 二进制传输不完整") from exc

    def shell(self, *args, timeout=10):
        result = self._adb("shell", "-T", self._command(args), timeout=timeout)
        return _text(result).replace("\r\n", "\n")

    def exec_out(self, *args, timeout=10):
        # exec-out is transparent to binary output but adb does not forward the
        # remote exit status. Check a trailer so failed or truncated reads never
        # become a log chunk or a PNG that happens to look complete.
        command = self._command(args)
        result = self._adb("exec-out", command + "; printf '\\nLUSHI_EXIT:%d\\n' \"$?\"", timeout=timeout)
        payload, marker, status = result.rpartition(b"\nLUSHI_EXIT:")
        if status == b"86\n" and b"LUSHI_MUMU_BOOT_CHANGED" in payload:
            raise EmergencyStop("MuMu 安卓实例已重启或变更，请重新连接")
        if not marker or status != b"0\n":
            raise RuntimeError("MuMu ADB 远端读取失败或数据传输中断")
        return payload

    def _window_dump(self):
        return self.shell("dumpsys", "window", "-a").replace("\r", "")

    def foreground_package(self):
        return _focus(self._window_dump()).current.partition("/")[0]

    def game_focused(self):
        focus = _focus(self._window_dump())
        return focus.current == self.component == focus.activity

    def game_surface(self):
        dump = self._window_dump()
        return _surface(dump, _focus(dump), self.component)

    def activate(self):
        focus = _focus(self._window_dump())
        # Let the user finish any guest permission/login dialog over the game.
        if self.package in (focus.current.partition("/")[0], focus.activity.partition("/")[0]):
            return
        result = self.shell("am", "start", "--user", "0", "-a", "android.intent.action.MAIN", "-c",
                            "android.intent.category.LAUNCHER", "-f", "0x10200000", "-n", self.component)
        if re.search(r"(?im)^(?:error|exception)", result):
            raise RuntimeError(f"无法在 MuMu 实例 {self.instance.index} 打开炉石传说")

    def screenshot(self):
        from PIL import Image, UnidentifiedImageError
        data = self.exec_out("screencap", "-p", timeout=8)
        try:
            with Image.open(BytesIO(data), formats=["PNG"]) as im:
                return im.convert("RGB")
        except (OSError, UnidentifiedImageError) as exc:
            raise RuntimeError("MuMu ADB 返回了不完整的截图") from exc

    @contextmanager
    def hold_touch(self, pos):
        command = self._command(("sh", "-c", _GUEST_PREVIEW, "lushi-preview", *pos))
        try:
            process = subprocess.Popen([str(self.adb), *_ADB_SERVER, "-s", self.serial, "shell", "-T", command],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise RuntimeError("无法在 MuMu 实例内启动手牌预览") from exc
        ready = threading.Event()
        held = threading.Event()
        released = threading.Event()

        def receive():
            try:
                for line in process.stdout:
                    if line.strip() == b"LUSHI_HELD":
                        held.set()
                        ready.set()
                    elif line.strip() == b"LUSHI_RELEASED":
                        released.set()
            finally:
                ready.set()

        with process:
            reader = threading.Thread(target=receive, daemon=True)
            reader.start()
            try:
                if not ready.wait(5) or not held.is_set():
                    raise RuntimeError("MuMu 未确认按住手牌，已中止预览")
                yield
            finally:
                try:
                    process.stdin.write(b"CANCEL\n")
                    process.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                try:
                    process.stdin.close()
                except OSError:
                    pass
                try:
                    code = process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    code = process.wait(timeout=2)
                reader.join(timeout=1)
                if code == 86:
                    raise EmergencyStop("MuMu 安卓实例已重启或变更，请重新连接")
                if not released.is_set():
                    # A lost acknowledgement may mean DOWN was already delivered.
                    # Only CANCEL may be retried, using the same serial and boot
                    # check as the original command. Never reconnect to a new VM.
                    try:
                        self.shell("input", "touchscreen", "-d", "0", "motionevent", "CANCEL", *pos, timeout=2)
                    except RuntimeError as exc:
                        raise EmergencyStop("MuMu 预览连接中断，无法确认收回触摸；请检查实例后重新启动") from exc
                    raise EmergencyStop("MuMu 预览连接中断，已收回触摸并停止运行")
                if code == 75:
                    raise InputPaused("MuMu 手牌预览等待超时，触摸已取消，请重新识别")
                if code:
                    raise EmergencyStop("MuMu 手牌预览意外结束，触摸已取消")


class MuMuDriver:
    """Normalised positions refer to the same cropped game surface as capture()."""

    def __init__(self, stop_event, device, *, read_only=False):
        self.stop_event = stop_event
        self.device = device
        self.read_only = bool(read_only)
        self.authorization_check = None
        if not self.read_only:
            from .licensing import LicenseManager
            self.authorization_check = LicenseManager().require_valid
        self._key_state = ctypes.windll.user32.GetAsyncKeyState if os.name == "nt" else lambda _: 0
        self._key_state(0x77)
        self._last_surface = None
        self._input_help = None
        self._has_touch = False
        self._gesture = threading.Lock()

    def stopped(self):
        if self.stop_event.is_set() or self._key_state(0x77) & 0x8001:
            self.stop_event.set()
            raise EmergencyStop("F8 / 停止指令")

    def _authorize(self):
        WindowsDriver._authorize_input(self)

    @contextmanager
    def _exclusive_input(self):
        if not self._gesture.acquire(blocking=False):
            raise InputPaused("MuMu 正在执行触摸，等待当前手势结束")
        try:
            yield
        finally:
            self._gesture.release()

    def foreground(self):
        self.stopped()
        return self.device.game_focused()

    def activate(self):
        with self._exclusive_input():
            self.stopped()
            self._authorize()
            self.device.activate()

    def guard(self, point=None, *, input=True):
        self.stopped()
        if input:
            self._authorize()
        surface = self.device.game_surface()
        if self._last_surface and self._last_surface != surface:
            raise InputPaused("MuMu 中的游戏区域已改变，正在重新识别画面")
        if point is not None:
            surface.pixel(point)
        self.stopped()
        return surface

    def capture(self):
        self.stopped()
        surface = self.device.game_surface()
        image = self.device.screenshot()
        if surface.screen != image.size or surface != self.device.game_surface():
            raise InputPaused("MuMu 截图期间画面改变，等待重新识别")
        self.stopped()
        self._last_surface = surface
        return image.crop(surface.bounds)

    def rect(self):
        surface = self.guard(input=False)
        return 0, 0, *surface.size

    def _input_supports(self, event):
        if self._input_help is None:
            self._input_help = self.device.shell("input", "help")
        if not any("motionevent " in line and re.search(rf"\b{event}\b", line)
                   for line in self._input_help.splitlines()):
            kind = "触摸事件" if event in ("DOWN", "CANCEL") else "鼠标事件"
            raise InputPaused(f"该 MuMu 安卓版本未提供所需的{kind}，请更新 MuMu 12")

    @contextmanager
    def preview(self, point):
        with self._exclusive_input():
            self._input_supports("DOWN")
            self._input_supports("CANCEL")
            surface = self.guard(point)
            with self.device.hold_touch(surface.pixel(point)):
                yield
            if self.guard() != surface:
                raise InputPaused("MuMu 手牌预览期间游戏区域已改变，请重新识别")

    def move(self, point):
        with self._exclusive_input():
            self._input_supports("HOVER_MOVE")
            pos = self.guard(point).pixel(point)
            self.device.shell("input", "mouse", "-d", "0", "motionevent", "HOVER_MOVE", *pos)

    def click(self, point, right=False):
        with self._exclusive_input():
            if right:
                self._input_supports("BUTTON_PRESS")
                self._input_supports("BUTTON_RELEASE")
            pos = self.guard(point).pixel(point)
            if right:
                self.device.shell("input", "mouse", "-d", "0", "motionevent", "BUTTON_PRESS", *pos, "right")
                self.device.shell("input", "mouse", "-d", "0", "motionevent", "BUTTON_RELEASE", *pos, "right")
                self._has_touch = False
            else:
                self.device.shell("input", "touchscreen", "-d", "0", "tap", *pos)
                self._has_touch = True

    def neutral(self, *, cancel=False):
        # A new run has no pending touch of its own. Never send Android BACK on
        # initialisation, or use a synthetic tap to dismiss a hover preview.
        if cancel and self._has_touch:
            self.click((.92, .68), right=True)
        else:
            self.move((.92, .68))

    def drag(self, start, end, duration=.5):
        if not math.isfinite(duration) or not .04 <= duration <= 2:
            raise ValueError("MuMu 拖动时长应在 0.04–2 秒之间")
        with self._exclusive_input():
            surface = self.guard()
            self.device.shell("input", "touchscreen", "-d", "0", "swipe", *surface.pixel(start), *surface.pixel(end),
                              round(duration * 1000))
            self._has_touch = True

    def escape(self):
        with self._exclusive_input():
            self.guard()
            self.device.shell("input", "keyboard", "-d", "0", "keyevent", "KEYCODE_BACK")
