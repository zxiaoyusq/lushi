import base64
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import sys
from threading import Event

from PIL import Image
import pytest

from lushi import mumu
from lushi.driver import EmergencyStop, InputPaused


PACKAGE = mumu.HEARTHSTONE_PACKAGE
ACTIVITY = PACKAGE + "/" + PACKAGE + ".HearthstoneActivity"
SERIAL = "127.0.0.1:16384"
BOOT = "12345678-aaaa-bbbb-cccc-012345678901"


def instance(index=0, **properties):
    return {"index": str(index), "name": f"设备{index}", "adb_host_ip": "127.0.0.1",
            "adb_port": 16384 + index * 32, "is_android_started": True, "is_process_started": True,
            "created_timestamp": 123456, **properties}


def display_dump(*, window=ACTIVITY, activity=PACKAGE + "/.HearthstoneActivity", inset="",
                 frame="[0,0][1920,1092]", size="1920x1092", token="adb2"):
    return ("WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)\n"
            "  Display: mDisplayId=0 rootTasks=4\n"
            f"    init=1092x1920 273dpi cur={size} app={size}\n"
            f"  mCurrentFocus=Window{{{token} u0 {window}}}\n"
            f"  mFocusedApp=ActivityRecord{{1f44 u0 {activity} t215}}\n"
            f"  WindowInsetsStateController\n    InsetsState\n{inset}\n"
            "WINDOW MANAGER WINDOWS (dumpsys window windows)\n"
            f"  Window #7 Window{{{token} u0 {window}}}:\n    mDisplayId=0 rootTaskId=2\n"
            f"    mFrame={frame} last={frame}\n")


def surface(**options):
    dump = display_dump(**options)
    return mumu._surface(dump, mumu._focus(dump), ACTIVITY)


def test_tools_only_use_the_companion_pair_from_the_selected_install(tmp_path, monkeypatch):
    local = tmp_path / "MuMu Test"
    tools = local / "nx_main"
    tools.mkdir(parents=True)
    manager = tools / "MuMuManager.exe"
    manager.touch()
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "adb.exe").touch()
    monkeypatch.setenv("PATH", str(other))
    with pytest.raises(RuntimeError, match="配套 adb"):
        mumu._tools(local)
    adb = tools / "adb.exe"
    adb.touch()
    for base in (local, tools, manager):
        assert mumu._tools(base) == (manager, adb)


def test_only_booted_manager_instances_can_be_selected(monkeypatch):
    data = {"0": instance(), "2": instance(2), "3": instance(3, is_android_started=False)}
    monkeypatch.setattr(mumu, "_run", lambda *_: json.dumps(data).encode())
    available = mumu._instances("manager")
    assert [(x.index, x.serial) for x in available] == [(0, SERIAL), (2, "127.0.0.1:16448")]
    assert mumu._select(available, "2").created_timestamp == 123456
    assert mumu._select(available[:1], "").index == 0
    with pytest.raises(RuntimeError, match="多个"):
        mumu._select(available, None)
    with pytest.raises(RuntimeError, match="未找到"):
        mumu._select([], None)
    with pytest.raises(RuntimeError, match="未启动"):
        mumu._select(available, 3)


@pytest.mark.parametrize("records", [
    {"0": instance(adb_host_ip="192.168.1.2")}, {"0": instance(adb_port=70000)},
    {"0": instance(index=1)}, {"0": instance(), "1": instance(1, adb_port=16384)},
])
def test_manager_does_not_redirect_adb_to_an_unverified_device(monkeypatch, records):
    monkeypatch.setattr(mumu, "_run", lambda *_: json.dumps(records).encode())
    with pytest.raises(RuntimeError, match="ADB 地址"):
        mumu._instances("manager")


def test_connect_only_runs_guest_commands_on_the_pinned_serial(monkeypatch):
    monkeypatch.setattr(mumu, "_tools", lambda _: (Path("manager"), Path("adb")))
    calls = []

    def run(program, args, **kwargs):
        if program.name == "manager":
            assert args == ["info", "-v", "all"]
            return json.dumps({"0": instance()}).encode()
        calls.append(args)
        assert args[:4] == ["-H", "127.0.0.1", "-P", "5037"]
        if "connect" in args:
            assert args[4:] == ["connect", SERIAL]
            return f"already connected to {SERIAL}\r\n".encode()
        assert args[4:6] == ["-s", SERIAL]
        if args[-1] == "get-state":
            return b"device\n"
        if args[-1] == "cat " + mumu._BOOT_ID:
            return BOOT.encode() + b"\n"
        assert BOOT in args[-1] and "resolve-activity" in args[-1]
        return (PACKAGE + "/.HearthstoneActivity\n").encode()

    monkeypatch.setattr(mumu, "_run", run)
    device = mumu.MuMuDevice.connect()
    assert device.serial == SERIAL and device.component == ACTIVITY
    assert len(calls) == 4


def mock_handshake(monkeypatch, failures):
    calls, sleeps = [], []
    monkeypatch.setattr(mumu, "_tools", lambda _: (Path("manager"), Path("adb.exe")))
    monkeypatch.setattr(mumu.time, "sleep", sleeps.append)

    def run(command, **kwargs):
        if command[0] == "manager":
            assert command[1:] == ["info", "-v", "all"]
            step, reply = "manager", json.dumps({"0": instance(), "1": instance(1)}).encode()
        elif command[5] == "connect":
            assert command[5:] == ["connect", SERIAL]
            step, reply = "connect", f"already connected to {SERIAL}\n".encode()
        else:
            assert command[5:7] == ["-s", SERIAL]
            if command[-1] == "get-state":
                step, reply = "state", b"device\n"
            elif "resolve-activity" in command[-1]:
                assert BOOT in command[-1]
                step, reply = "component", (PACKAGE + "/.HearthstoneActivity\n").encode()
            elif "input touchscreen" in command[-1]:
                step, reply = "input", b""
            else:
                assert "cat " + mumu._BOOT_ID in command[-1]
                step, reply = "boot", BOOT.encode() + b"\n"
        calls.append((step, command[-1]))
        code, stdout, stderr = failures[step].pop(0) if failures.get(step) else (0, reply, b"")
        return mumu.subprocess.CompletedProcess(command, code, stdout, stderr)

    monkeypatch.setattr(mumu.subprocess, "run", run)
    return calls, sleeps


@pytest.mark.parametrize("step,result", [
    ("boot", (1, b"", b"error: closed\r\n")), ("component", (1, b"", b"adb.exe: error: closed\n")),
    ("state", (0, b"offline\n", b"")), ("state", (1, b"", b"error: device offline\n")),
])
def test_waking_adb_retries_only_the_same_instance_read_handshake(monkeypatch, step, result):
    calls, sleeps = mock_handshake(monkeypatch, {step: [result]})
    device = mumu.MuMuDevice.connect(index=0)
    assert device.boot_id == BOOT and device.component == ACTIVITY
    stages = [name for name, _ in calls]
    assert stages.count("manager") == stages.count("connect") == 1
    assert stages.count(step) == 2 and sleeps == [.25]
    if step == "component":
        boot_commands = [cmd for name, cmd in calls if name == "boot"]
        assert BOOT not in boot_commands[0] and BOOT in boot_commands[1]


def test_permanently_closed_connection_stops_after_two_bounded_retries(monkeypatch):
    calls, sleeps = mock_handshake(monkeypatch, {"boot": [(1, b"", b"error: closed")] * 3})
    with pytest.raises(RuntimeError, match="closed"):
        mumu.MuMuDevice.connect(index=0)
    assert sum(name == "boot" for name, _ in calls) == 3 and sleeps == [.25, .5]


@pytest.mark.parametrize("step,result,match", [
    ("state", (0, b"unauthorized", b""), "未授权"), ("boot", (1, b"", b"cat: Permission denied"), "Permission denied"),
    ("boot", (0, b"malformed\n", b""), "启动信息"), ("component", (0, b"No activity found\n", b""), "未找到"),
    ("component", (86, b"", b"LUSHI_MUMU_BOOT_CHANGED\n"), "实例已重启"),
])
def test_nontransport_failures_never_retry_handshake(monkeypatch, step, result, match):
    calls, sleeps = mock_handshake(monkeypatch, {step: [result]})
    with pytest.raises(RuntimeError, match=match):
        mumu.MuMuDevice.connect(index=0)
    assert sum(name == step for name, _ in calls) == 1 and sleeps == []


@pytest.mark.parametrize("event,points", [("tap", [100, 120]), ("swipe", [90, 100, 120, 130, 500]),
                                         ("motionevent", ["DOWN", 100, 120])])
def test_transport_failure_after_connect_never_repeats_guest_input(monkeypatch, event, points):
    calls, sleeps = mock_handshake(monkeypatch, {"input": [(1, b"", b"error: closed")]})
    device = mumu.MuMuDevice.connect(index=0)
    with pytest.raises(RuntimeError, match="closed"):
        device.shell("input", "touchscreen", "-d", "0", event, *points)
    assert sum(name == "input" for name, _ in calls) == 1 and sleeps == []


def test_binary_transport_handles_text_mode_adb_and_preserves_trailer_literals(monkeypatch):
    device = mumu.MuMuDevice("adb", mumu.MuMuInstance(0, "设备", SERIAL, 1))
    device.boot_id = BOOT
    payload = b"\x00\xff\x1a\r\n\nLUSHI_EXIT:0\n"

    def run(*args, data=None, timeout):
        assert BOOT in args[-1] and "'abc def;g'" in args[-1]
        if args[0] == "shell":
            assert args[1] == "-T" and "base64 -d" in args[-1]
            assert data == base64.b64encode(payload)
            return base64.b64encode(payload) + b"\r\n"
        assert args[0] == "exec-out" and data is None
        return payload + b"\nLUSHI_EXIT:0\n"

    monkeypatch.setattr(device, "_adb", run)
    assert device.shell_bytes("printf", "abc def;g", data=payload) == payload
    assert device.exec_out("printf", "abc def;g") == payload


@pytest.mark.parametrize("wire,exception", [(b"partial data", RuntimeError), (b"missing\nLUSHI_EXIT:1\n", RuntimeError),
                                           (b"LUSHI_MUMU_BOOT_CHANGED\n\nLUSHI_EXIT:86\n", EmergencyStop)])
def test_failed_or_old_guest_read_never_becomes_data(monkeypatch, wire, exception):
    device = mumu.MuMuDevice("adb", mumu.MuMuInstance(0, "设备", SERIAL, 1))
    monkeypatch.setattr(device, "_adb", lambda *args, **kwargs: wire)
    with pytest.raises(exception):
        device.exec_out("cat", "/sdcard/file")


@pytest.mark.parametrize("changes", [
    {"window": "com.android.permissioncontroller/.GrantPermissionsActivity"},
    {"activity": "app.lawnchair/.LawnchairLauncher"}, {"window": "NotificationShade"},
    {"window": PACKAGE + "/.BrowserActivity"},
])
def test_both_focused_game_window_and_activity_are_required(changes):
    with pytest.raises(InputPaused, match="前台"):
        surface(**changes)


def test_rotation_game_frame_and_visible_android_bars_define_one_coordinate_system():
    game = surface(frame="[18,0][1902,1092]", inset=(
        "InsetsSource type=ITYPE_STATUS_BAR frame=[0,0][1920,41] visible=true\n"
        "InsetsSource type=ITYPE_NAVIGATION_BAR frame=[0,1068][1920,1092] visible=true\n"
        "InsetsSource type=ITYPE_IME frame=[0,800][1920,1092] visible=false"))
    assert game.screen == (1920, 1092)
    assert game.bounds == (18, 41, 1902, 1068)
    assert game.pixel((.5, .5)) == (960, 554)
    with pytest.raises(ValueError):
        game.pixel((1.01, .5))


@pytest.mark.parametrize("options", [
    {"frame": "[0,0][1092,1920]", "size": "1092x1920"}, {"frame": "[250,0][1922,1000]"},
    {"inset": "InsetsSource type=ITYPE_IME frame=[0,700][1920,1092] visible=true"},
    {"inset": "InsetsSource type=ITYPE_NAVIGATION_BAR frame=[930,1030][1050,1060] visible=true"},
])
def test_unsafe_or_portrait_surface_pauses(options):
    with pytest.raises(InputPaused):
        surface(**options)


class FakeDevice:
    def __init__(self):
        self.surface = surface(frame="[20,10][1900,1080]")
        self.inputs = []
        self.help = "motionevent DOWN CANCEL HOVER_MOVE BUTTON_PRESS BUTTON_RELEASE"

    def game_surface(self):
        return self.surface

    def shell(self, *args):
        if args == ("input", "help"):
            return self.help
        self.inputs.append(args)
        return ""

    def screenshot(self):
        return Image.new("RGB", self.surface.screen)

    def activate(self):
        self.inputs.append("activate")

    @contextmanager
    def hold_touch(self, pos):
        self.inputs.append(("DOWN", pos))
        try:
            yield
        finally:
            self.inputs.append(("CANCEL", pos))


def driver(read_only=False):
    device = FakeDevice()
    adapter = mumu.MuMuDriver(Event(), device, read_only=True)
    adapter.read_only = read_only
    adapter._key_state = lambda _: 0
    if not read_only:
        adapter.authorization_check = lambda: {}
    return adapter, device


def test_per_instance_capture_tap_drag_and_actual_nonpressing_hover():
    d, device = driver()
    assert d.capture().size == (1880, 1070) and d.rect() == (0, 0, 1880, 1070)
    d.neutral(cancel=True)
    d.move((.5, .5))
    d.click((.5, .5))
    d.drag((.5, .5), (.25, .75))
    d.neutral(cancel=True)
    assert device.inputs == [
        ("input", "mouse", "-d", "0", "motionevent", "HOVER_MOVE", 1749, 737),
        ("input", "mouse", "-d", "0", "motionevent", "HOVER_MOVE", 960, 545),
        ("input", "touchscreen", "-d", "0", "tap", 960, 545),
        ("input", "touchscreen", "-d", "0", "swipe", 960, 545, 490, 812, 500),
        ("input", "mouse", "-d", "0", "motionevent", "BUTTON_PRESS", 1749, 737, "right"),
        ("input", "mouse", "-d", "0", "motionevent", "BUTTON_RELEASE", 1749, 737, "right"),
    ]


@pytest.mark.parametrize("method,args", [("click", ((.5, .5),)), ("move", ((.5, .5),)), ("escape", ()),
                                        ("drag", ((.5, .5), (.6, .3))), ("activate", ())])
@pytest.mark.parametrize("gate,exception", [("observe", InputPaused), ("f8", EmergencyStop), ("license", RuntimeError)])
def test_all_automatic_controls_require_authorization_and_respect_f8(method, args, gate, exception):
    d, device = driver(read_only=(gate == "observe"))
    if gate == "f8":
        d._key_state = lambda _: 0x8000
    if gate == "license":
        def expired():
            raise RuntimeError("expired")
        d.authorization_check = expired
    with pytest.raises(exception):
        getattr(d, method)(*args)
    assert device.inputs == []


def test_guard_blocks_old_positions_until_new_frame_uses_new_geometry():
    d, device = driver()
    d.capture()
    device.surface = replace(device.surface, bounds=(10, 0, 1900, 1070))
    with pytest.raises(InputPaused, match="重新识别"):
        d.click((.5, .5))
    assert device.inputs == []
    d.capture()
    d.click((.5, .5))
    assert device.inputs[-1][-2:] == (955, 535)


def test_unstable_capture_and_unavailable_hover_refuse_without_touch(monkeypatch):
    d, device = driver()
    s = device.surface
    surfaces = iter([s, replace(s, token="feed")])
    monkeypatch.setattr(device, "game_surface", lambda: next(surfaces))
    with pytest.raises(InputPaused, match="截图"):
        d.capture()
    device.help = "tap swipe"
    with pytest.raises(InputPaused, match="鼠标事件"):
        d.move((.5, .5))
    assert device.inputs == []


def test_device_screenshot_accepts_only_a_complete_png(monkeypatch):
    d = mumu.MuMuDevice("adb", mumu.MuMuInstance(0, "设备", SERIAL, 1))
    buf = BytesIO()
    Image.new("RGBA", (8, 4), (35, 99, 22, 255)).save(buf, format="PNG")
    monkeypatch.setattr(d, "exec_out", lambda *args, **kwargs: buf.getvalue())
    assert d.screenshot().getpixel((0, 0)) == (35, 99, 22)
    monkeypatch.setattr(d, "exec_out", lambda *args, **kwargs: buf.getvalue()[:30])
    with pytest.raises(RuntimeError, match="不完整"):
        d.screenshot()


def test_touch_preview_exposes_a_capture_and_rejects_competing_input():
    d, device = driver()
    with d.preview((.5, .5)):
        assert d.capture().size == (1880, 1070)
        assert device.inputs == [("DOWN", (960, 545))]
        with pytest.raises(InputPaused, match="当前手势"):
            d.click((.4, .7))
        with pytest.raises(InputPaused, match="当前手势"):
            with d.preview((.4, .7)):
                pytest.fail("nested preview")
    assert device.inputs == [("DOWN", (960, 545)), ("CANCEL", (960, 545))]
    d.click((.5, .5))
    assert device.inputs[-1][-3:] == ("tap", 960, 545)


@pytest.mark.parametrize("failure,exception", [("stop", EmergencyStop), ("size", InputPaused),
                                              ("background", InputPaused), ("exception", ValueError),
                                              ("license", RuntimeError)])
def test_held_contact_is_cancelled_at_its_original_position_on_every_exit(failure, exception, monkeypatch):
    d, device = driver()
    with pytest.raises(exception):
        with d.preview((.5, .5)):
            if failure == "stop":
                d.stop_event.set()
            elif failure == "size":
                device.surface = replace(device.surface, token="feed", bounds=(0, 0, 1000, 600))
            elif failure == "background":
                def overlay():
                    raise InputPaused("系统弹窗")
                monkeypatch.setattr(device, "game_surface", overlay)
            elif failure == "license":
                def expired():
                    raise RuntimeError("expired")
                d.authorization_check = expired
            else:
                raise ValueError("OCR failed")
    assert device.inputs == [("DOWN", (960, 545)), ("CANCEL", (960, 545))]


@pytest.mark.parametrize("gate", ["unsupported", "observe", "background", "stopped"])
def test_preview_refuses_before_down_if_cleanup_or_input_is_not_available(gate, monkeypatch):
    d, device = driver(read_only=(gate == "observe"))
    if gate == "unsupported":
        device.help = "DOWN UP tap"
    elif gate == "background":
        def blocked():
            raise InputPaused("系统对话框")
        monkeypatch.setattr(device, "game_surface", blocked)
    elif gate == "stopped":
        d.stop_event.set()
    with pytest.raises((InputPaused, EmergencyStop)):
        with d.preview((.5, .5)):
            pytest.fail("contact should not be sent")
    assert device.inputs == []


@pytest.mark.parametrize("scenario", ["normal", "timeout", "disconnect", "replaced"])
def test_guest_preview_protocol_checks_release_on_one_transport(monkeypatch, scenario):
    device = mumu.MuMuDevice("adb", mumu.MuMuInstance(0, "设备", SERIAL, 1))
    device.boot_id = BOOT
    fallback = []
    monkeypatch.setattr(device, "shell", lambda *args, **kwargs: fallback.append(args))
    # Exercise the host's pipe and acknowledgement handling using a small local
    # stand-in for adb. No Windows mouse or connected emulator is involved.
    launch = mumu.subprocess.Popen

    def fake_adb(command, **kwargs):
        assert command[5:9] == ["-s", SERIAL, "shell", "-T"]
        remote = command[-1]
        assert BOOT in remote and "motionevent DOWN" in remote and "motionevent CANCEL" in remote
        assert "motionevent UP" not in remote and "trap release EXIT" in remote
        script = "import sys\n"
        if scenario == "replaced":
            script += "sys.exit(86)"
        else:
            script += "print('LUSHI_HELD',flush=True)\nassert sys.stdin.readline().strip()=='CANCEL'\n"
            if scenario != "disconnect":
                script += "print('LUSHI_RELEASED',flush=True)\n"
            exit_code = {"normal": 0, "timeout": 75, "disconnect": 1}[scenario]
            script += f"sys.exit({exit_code})"
        return launch([sys.executable, "-u", "-c", script], **kwargs)

    monkeypatch.setattr(mumu.subprocess, "Popen", fake_adb)
    if scenario == "normal":
        with device.hold_touch((120, 160)):
            pass
    else:
        with pytest.raises(InputPaused if scenario == "timeout" else EmergencyStop):
            with device.hold_touch((120, 160)):
                assert scenario != "replaced"
    assert fallback == ([("input", "touchscreen", "-d", "0", "motionevent", "CANCEL", 120, 160)]
                        if scenario == "disconnect" else [])
