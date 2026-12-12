import hashlib
import json
import plistlib
import sys
from types import SimpleNamespace

import pytest

from lushi import backend, cards, licensing
from lushi.config import Config
from lushi.engine import Engine
from lushi.vision import Scene


def test_mac_uses_stable_hardware_id_and_rejects_unreadable_hardware(monkeypatch):
    identifier = "FDB045AB-2136-4BA4-A916-45506A9201FA"
    hardware = [{"IOPlatformUUID": identifier}]
    def read_id(command, **options):
        assert command[0] == "/usr/sbin/ioreg" and options["timeout"] > 0
        return SimpleNamespace(stdout=plistlib.dumps(hardware))
    monkeypatch.setattr(licensing, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(licensing.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(licensing.subprocess, "run", read_id)
    expected = hashlib.sha256(("lushi-license-device-v1\0macos:" + identifier.lower()).encode()).hexdigest()
    assert licensing.device_identifier() == expected
    hardware[0]["IOPlatformUUID"] = identifier.lower()
    assert licensing.device_identifier() == expected
    hardware.clear()
    with pytest.raises(licensing.LicenseError) as error:
        licensing.device_identifier()
    assert error.value.code == "DEVICE_UNAVAILABLE"


def test_packaged_card_database_read_without_writing_to_bundle(tmp_path, monkeypatch):
    resources = tmp_path / "LushiLocal.app/Contents/Resources"
    public = resources / "runtime/cards.json"
    public.parent.mkdir(parents=True)
    public.write_text('[{"id":"bundled"}]', encoding="utf-8")
    user = tmp_path / "Application Support/LushiLocal/runtime"
    monkeypatch.setattr(cards, "RESOURCE_ROOT", resources)
    monkeypatch.setattr(cards, "DATA", user)
    assert cards.Cards(auto_download=False).get("bundled") and not user.exists()
    user.mkdir(parents=True)
    (user / "cards.json").write_text('[{"id":"updated"}]', encoding="utf-8")
    assert cards.Cards(auto_download=False).get("updated")
    assert json.loads(public.read_text())[0]["id"] == "bundled"


def test_observer_routes_to_mac_driver_and_closes_it(tmp_path, monkeypatch):
    install = tmp_path / "Hearthstone"
    executable = install / "Hearthstone.app/Contents/MacOS/Hearthstone"
    executable.parent.mkdir(parents=True)
    executable.touch()
    config = Config(backend="macos", install_dir=str(install / "Hearthstone.app"))
    calls, events = [], []
    class Observer:
        def __init__(self, stop, path, *, read_only):
            assert path == config.install_dir and read_only
        def stopped(self):
            pass
        def foreground(self):
            return True
        def close(self):
            calls.append("closed")
    monkeypatch.setattr("lushi.mac_driver.MacDriver", Observer)
    monkeypatch.setattr("lushi.engine.DATA", tmp_path / "records")
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: pytest.fail("观察不应请求授权"))
    monkeypatch.setattr("lushi.engine.Vision", lambda: None)
    catalog = cards.Cards(data=[{"id": "test-card"}])
    monkeypatch.setattr(cards, "Cards", lambda: catalog)
    monkeypatch.setattr("lushi.policy.Policy", lambda *args, **kwargs: None)
    engine = Engine(config, events.append)
    def observe_once(state):
        calls.append("observed")
        engine.stop()
    engine.observe = observe_once
    engine.run(observe=True)
    assert engine.log_install_dir == str(install)
    assert calls == ["observed", "closed"]
    assert not [event for event in events if event["event"] == "error"]


def test_mac_automatic_play_refuses_to_start_with_disabled_logs(tmp_path, monkeypatch):
    install = tmp_path / "Hearthstone"
    executable = install / "Hearthstone.app/Contents/MacOS/Hearthstone"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr("lushi.config.log_config_path", lambda: tmp_path / "missing-log.config")
    monkeypatch.setattr("lushi.engine.DATA", tmp_path / "records")
    monkeypatch.setattr("lushi.licensing.LicenseManager", lambda: SimpleNamespace(
        refresh_if_needed=lambda: None, require_valid=lambda: None))
    monkeypatch.setattr("lushi.mac_driver.MacDriver", lambda *args, **kw: pytest.fail("游戏日志须先配置"))
    events = []
    Engine(Config(backend="macos", install_dir=str(install)), events.append).run()
    assert any(e["event"] == "error" and "启用游戏日志" in e["message"] for e in events)


def test_mac_cli_diagnosis_uses_read_only_capture(tmp_path, monkeypatch):
    from lushi import __main__ as cli
    config = Config(backend="macos", install_dir=str(tmp_path / "Hearthstone.app"))
    calls = []
    class Capture:
        def __init__(self, _, directory, *, read_only):
            assert read_only and directory == config.install_dir
        def capture(self):
            return SimpleNamespace(save=lambda _: None)
        def rect(self):
            return (0, 20, 1000, 600)
        def close(self):
            calls.append("closed")
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: config))
    monkeypatch.setattr("lushi.mac_driver.MacDriver", Capture)
    monkeypatch.setattr("lushi.vision.Vision", lambda: SimpleNamespace(read=lambda _: Scene([])))
    monkeypatch.setattr("lushi.config.DATA", tmp_path / "new/records")
    monkeypatch.setattr(sys, "argv", ["lushi", "diagnose"])
    cli.main()
    report = json.loads((tmp_path / "new/records/diagnostic.json").read_text(encoding="utf-8"))
    assert report["rect"] == [0, 20, 1000, 600] and calls == ["closed"]
    assert backend.deck_install(config) == str(tmp_path)


def test_mac_cli_check_reports_permissions_without_starting_driver(tmp_path, monkeypatch, capsys):
    from lushi import __main__ as cli
    executable = tmp_path / "Hearthstone.app/Contents/MacOS/Hearthstone"
    executable.parent.mkdir(parents=True)
    executable.touch()
    permissions = {"screen_capture": True, "accessibility": False, "input_monitoring": False}
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: cls(backend="macos", install_dir=str(tmp_path))))
    monkeypatch.setattr("lushi.config.log_config_path", lambda: tmp_path / "log.config")
    monkeypatch.setattr("lushi.mac_driver.mac_permissions", lambda: permissions)
    monkeypatch.setattr("lushi.mac_driver.MacDriver", lambda *args: pytest.fail("check must be passive"))
    monkeypatch.setattr(sys, "argv", ["lushi", "check"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["mac_permissions"] == permissions


@pytest.mark.parametrize("observe,scheduled", [(False, False), (False, True), (True, False)])
def test_mac_missing_access_keeps_console_visible_and_never_starts_engine(monkeypatch, observe, scheduled):
    from lushi.ui import App
    from lushi.mac_driver import MAC_PERMISSIONS

    permissions = {"screen_capture": not observe, "accessibility": False, "input_monitoring": False}
    monkeypatch.setattr("lushi.mac_driver.mac_permissions", lambda: permissions)
    monkeypatch.setattr("lushi.engine.Engine", lambda *a, **kw: pytest.fail("cannot create engine before permissions"))
    phases, messages, tabs, stopped = [], [], [], []
    app = SimpleNamespace(
        running=False, license_busy=False, log_setup_busy=False, _save=lambda **kw: True,
        config_data=Config(backend="macos"), license_manager=SimpleNamespace(status=lambda: {"valid": True}),
        tabs=SimpleNamespace(select=tabs.append), _log=lambda *a: None,
        phase_var=SimpleNamespace(set=phases.append, get=lambda: phases[-1]),
        message_var=SimpleNamespace(set=messages.append),
        mac_permission_buttons={k: SimpleNamespace(configure=lambda **kw: None) for k in MAC_PERMISSIONS},
        mac_permission_label=SimpleNamespace(configure=lambda **kw: None), _disarm=lambda: stopped.append(True),
        iconify=lambda: pytest.fail("missing permissions must remain visible"))
    app._refresh_mac_permissions = lambda **kw: App._refresh_mac_permissions(app, **kw)
    App._start(app, observe=observe, scheduled=scheduled)
    assert tabs == [0] and phases == ["等待系统权限"] and bool(stopped) == scheduled
    assert ("屏幕录制" in messages[-1]) == observe
    assert ("辅助功能" in messages[-1]) != observe and ("输入监控" in messages[-1]) != observe
    permissions["screen_capture"] = True
    assert app._refresh_mac_permissions(observe=True) == ""
    permissions.update(accessibility=True, input_monitoring=True)
    assert app._refresh_mac_permissions() == ""
    assert phases[-1] == "等待开始" and "已就绪" in messages[-1]
