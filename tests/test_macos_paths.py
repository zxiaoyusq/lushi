import configparser
from datetime import datetime
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lushi import backend, config
from lushi.arena_task import _scan
from lushi.logs import LogFollower


@pytest.fixture
def mac_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(config, "sys", SimpleNamespace(platform="darwin"))
    return tmp_path


def make_install(folder):
    app = folder / "Hearthstone.app"
    executable = app / "Contents/MacOS/Hearthstone"
    executable.parent.mkdir(parents=True)
    executable.touch()
    return app


def test_mac_defaults_and_custom_bundle_selection(mac_home):
    folder = mac_home / "Applications/Hearthstone"
    app = make_install(folder)
    assert config.Config().backend == "macos"
    assert config.detect_install() in (str(folder), "/Applications/Hearthstone", "/Applications")
    for selected in (app, folder):
        c = config.Config(install_dir=str(selected))
        path = mac_home / "Library/Application Support/LushiLocal/config.json"
        c.save(path)
        assert config.Config.load(path) == c
        assert config.mac_install_root(selected) == folder
    with pytest.raises(ValueError, match="Hearthstone.app"):
        config.Config(install_dir=str(app / "Contents")).validate()


def test_mac_log_configuration_merges_user_preferences(mac_home):
    path = mac_home / "Library/Preferences/Blizzard/Hearthstone/log.config"
    path.parent.mkdir(parents=True)
    previous = "[Other]\nSetting=unchanged\n"
    path.write_text(previous, encoding="utf-8")
    assert config.enable_logs() == path
    parsed = configparser.ConfigParser()
    parsed.read(path, encoding="utf-8")
    assert parsed["Other"]["Setting"] == "unchanged"
    assert all(parsed.getboolean(section, "FilePrinting") for section in ("Power", "Decks", "Arena"))
    assert next(path.parent.glob("log.config.*.bak")).read_text(encoding="utf-8") == previous


@pytest.mark.parametrize("custom", [False, True])
def test_mac_enabling_existing_logs_preserves_running_session(mac_home, custom):
    install = mac_home / "Applications/Hearthstone"
    (install / "Logs/Hearthstone_2020_01_02_00_00_00").mkdir(parents=True)
    client = config.Config(install_dir=str(install))
    path = config.enable_logs()
    if custom:
        settings = path.read_text(encoding="utf-8").replace("ConsolePrinting=False", "ConsolePrinting=True")
        path.write_text("# custom\n" + settings.replace("Verbose=True", "verbose=true"), encoding="utf-8-sig")
    modified = datetime(2020, 1, 1).timestamp()
    os.utime(path, (modified, modified))
    original = path.read_bytes()

    message = backend.enable_backend_logs(client)

    assert path.stat().st_mtime == modified
    assert path.read_bytes() == original
    assert not list(path.parent.glob("log.config.*.bak"))
    assert config.mac_log_setup_issue(str(install), "arena") == ""
    assert "无需重启" in message and str(path) in message


def test_mac_reenabling_disabled_logs_still_requires_restart(mac_home):
    install = mac_home / "Applications/Hearthstone"
    (install / "Logs/Hearthstone_2020_01_02_00_00_00").mkdir(parents=True)
    path = config.enable_logs()
    original = path.read_text(encoding="utf-8").replace("Verbose=True", "Verbose=False", 1)
    path.write_text(original, encoding="utf-8")

    message = backend.enable_backend_logs(config.Config(install_dir=str(install)))

    assert "重新打开炉石" in message and str(path) in message
    assert "Verbose=False" not in path.read_text(encoding="utf-8")
    assert next(path.parent.glob("log.config.*.bak")).read_text(encoding="utf-8") == original


def test_mac_cli_enables_logs_without_running_the_game(mac_home, monkeypatch, capsys):
    from lushi import __main__ as cli

    monkeypatch.setattr(config.Config, "load", classmethod(lambda cls: cls(backend="macos")))
    monkeypatch.setattr(sys, "argv", ["lushi", "enable-logs"])

    cli.main()

    path = config.log_config_path()
    assert path.is_file()
    assert str(path) in capsys.readouterr().out


def test_mac_log_setup_checks_mode_and_restart_without_waiting_for_first_match(mac_home):
    install = mac_home / "Applications/Hearthstone"
    session = install / "Logs/Hearthstone_2026_12_10_20_00_00"
    session.mkdir(parents=True)
    assert "启用游戏日志" in config.mac_log_setup_issue(str(install), "casual")

    settings = config.enable_logs()
    modified = datetime(2026, 12, 10, 20, 5).timestamp()
    os.utime(settings, (modified, modified))
    assert "在日志配置前启动" in config.mac_log_setup_issue(str(install), "casual")

    (install / "Logs/Hearthstone_2026_12_10_20_10_00").mkdir()
    assert config.mac_log_setup_issue(str(install), "casual") == ""
    settings.write_text(settings.read_text(encoding="utf-8").split("[Arena]", 1)[0], encoding="utf-8")
    os.utime(settings, (modified, modified))
    assert config.mac_log_setup_issue(str(install), "casual") == ""
    assert "启用游戏日志" in config.mac_log_setup_issue(str(install), "arena")


def test_mac_log_setup_requires_session_evidence_in_flat_log_directory(mac_home):
    install = mac_home / "Applications/Hearthstone"
    logs = install / "Logs"
    logs.mkdir(parents=True)
    config.enable_logs()

    assert "尚未找到炉石会话日志" in config.mac_log_setup_issue(str(install), "casual")

    (logs / "Decks.log").touch()
    assert config.mac_log_setup_issue(str(install), "casual") == ""


def test_bundle_path_reads_same_decks_power_and_arena_receipts_as_install(tmp_path):
    folder = tmp_path / "Custom Games/Hearthstone"
    bundle = make_install(folder)
    session = folder / "Logs/Hearthstone_2026_12_07_15_00_00"
    session.mkdir(parents=True)
    (session / "Decks.log").write_text("D 12:00:00 ### 快攻瞎\nD 12:00:01 AAECAAAAAA==\n", encoding="utf-8")
    (session / "Power.log").write_text("D 12:00:01 power sample\n", encoding="utf-8")
    (session / "Arena.log").write_text("D 12:00:02 DraftManager.OnBegin - Got new draft deck with ID: 41\n",
                                       encoding="utf-8")
    assert config.latest_session(str(bundle)) == session
    assert config.decks(str(bundle)) == config.decks(str(folder))
    assert config.decks(str(bundle))[0]["name"] == "快攻瞎"
    follower = LogFollower(str(bundle))
    assert follower.poll() == 1 and follower.path == session / "Power.log"
    assert _scan(str(bundle))["ids"] == {"41"}


def test_frozen_resource_lookup_separates_app_bundle_from_user_files(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "user"))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    contents = tmp_path / "Lushi.app/Contents/Frameworks"
    monkeypatch.setattr(sys, "_MEIPASS", str(contents), raising=False)
    settings = runpy.run_path(config.__file__)
    assert settings["RESOURCE_ROOT"] == contents
    assert settings["ROOT"] == tmp_path / "user/Library/Application Support/LushiLocal"
    assert settings["DATA"] == settings["ROOT"] / "runtime"
