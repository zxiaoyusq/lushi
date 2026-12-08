import configparser
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from lushi import config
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
