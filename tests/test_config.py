from datetime import datetime
import base64
import configparser
from types import SimpleNamespace
import pytest
from lushi.config import Config, decks, enable_logs, in_schedule


@pytest.fixture(autouse=True)
def windows_host(monkeypatch):
    # These compatibility cases use an existing Windows installation and log.config.
    monkeypatch.setattr("lushi.config.sys", SimpleNamespace(platform="win32"))


@pytest.mark.parametrize("start,end,hour,minute,expected", [
    ("20:00", "23:00", 20, 0, True),
    ("20:00", "23:00", 23, 0, False),
    ("23:00", "02:00", 23, 0, True),
    ("23:00", "02:00", 1, 59, True),
    ("23:00", "02:00", 2, 0, False),
    ("23:00", "02:00", 12, 0, False),
    ("00:00", "00:00", 17, 42, True),
])
def test_schedule_boundaries(start, end, hour, minute, expected):
    assert in_schedule(start, end, datetime(2026, 11, 5, hour, minute)) is expected


def test_config_roundtrip_and_coordinate_defaults_merge(tmp_path):
    (tmp_path / "Hearthstone.exe").touch()
    config = Config(install_dir=str(tmp_path), deck_name="快攻瞎")
    path = tmp_path / "settings.json"
    config.save(path)
    loaded = Config.load(path)
    assert loaded.deck_name == "快攻瞎"
    assert loaded.points == config.points
    path.write_text('{"points":{"end_turn":[0.8,0.5]}}', encoding="utf-8")
    loaded = Config.load(path)
    assert loaded.points["end_turn"] == [0.8, 0.5]
    assert "hero_enemy" in loaded.points
    assert (loaded.backend, loaded.mumu_index, loaded.mumu_dir) == ("windows", 0, "")


def test_mumu_config_roundtrip_without_windows_game(tmp_path):
    config = Config(backend="mumu", mumu_index=3, mumu_dir=str(tmp_path))
    path = tmp_path / "config.json"
    config.save(path)
    assert Config.load(path) == config
    Config(backend="mumu").validate()
    with pytest.raises(ValueError, match="Hearthstone.exe"):
        Config(install_dir=str(tmp_path)).validate()


@pytest.mark.parametrize("fields", [dict(backend="adb"), dict(backend="mumu", mumu_index=True),
                                   dict(backend="mumu", mumu_index=-1), dict(backend="mumu", mumu_dir=None)])
def test_reject_invalid_device_binding(fields):
    with pytest.raises(ValueError):
        Config(**fields).validate()


@pytest.mark.parametrize("goal,task,mode", [(True, "task", "arena"), (11, "task", "arena"),
                                          (10, "", "arena"), (10, "../x", "arena"),
                                          (10, "task", "casual")])
def test_invalid_ticket_task_cannot_start(tmp_path, goal, task, mode):
    (tmp_path / "Hearthstone.exe").touch()
    with pytest.raises(ValueError):
        Config(install_dir=str(tmp_path), mode=mode,
               arena_ticket_goal=goal, arena_task_id=task).validate()


def test_ticket_task_identity_survives_config_roundtrip(tmp_path):
    (tmp_path / "Hearthstone.exe").touch()
    config = Config(install_dir=str(tmp_path), mode="arena", arena_ticket_goal=10,
                    arena_task_id="arena-20261116-ten")
    path = tmp_path / "task-config.json"
    config.save(path)
    loaded = Config.load(path)
    assert loaded.arena_ticket_goal == 10
    assert loaded.arena_task_id == config.arena_task_id


@pytest.mark.parametrize("enabled", [False, True])
def test_auto_focus_is_optional_and_survives_roundtrip(tmp_path, enabled):
    (tmp_path / "Hearthstone.exe").touch()
    config = Config(install_dir=str(tmp_path), auto_focus=enabled)
    path = tmp_path / "focus-config.json"
    config.save(path)
    assert Config.load(path).auto_focus is enabled
    path.write_text('{}', encoding="utf-8")
    assert Config.load(path).auto_focus is False


@pytest.mark.parametrize("value", [0, 1, "true", "false", None, [], {}])
def test_auto_focus_requires_a_real_boolean(tmp_path, value):
    (tmp_path / "Hearthstone.exe").touch()
    with pytest.raises(ValueError, match="自动恢复前台"):
        Config(install_dir=str(tmp_path), auto_focus=value).validate()


@pytest.mark.parametrize("field,value", [("max_games", 0), ("action_delay", 0.1), ("max_minutes", 0),
                                        ("schedule_start", "24:00"), ("deck_name", "  ")])
def test_invalid_runtime_settings_fail_before_start(tmp_path, field, value):
    (tmp_path / "Hearthstone.exe").touch()
    config = Config(install_dir=str(tmp_path))
    setattr(config, field, value)
    with pytest.raises(ValueError):
        config.validate()


def test_log_setup_preserves_other_sections_and_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    path = tmp_path / "Blizzard/Hearthstone/log.config"
    path.parent.mkdir(parents=True)
    original = "[Other]\nKeepMe=custom\n[Power]\nLogLevel=0\n"
    path.write_text(original, encoding="utf-8")
    assert enable_logs() == path
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")
    assert parser["Other"]["KeepMe"] == "custom"
    assert parser["Power"]["FilePrinting"] == "True"
    assert parser["Decks"]["LogLevel"] == "1"
    backups = list(path.parent.glob("log.config.*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original


def test_decks_retains_format_and_latest_definition(tmp_path):
    session = tmp_path / "Logs/Hearthstone_2026_11_05_01_00_00"
    session.mkdir(parents=True)
    standard = base64.b64encode(bytes([0, 1, 2, 0, 0, 0, 0])).decode()
    wild = base64.b64encode(bytes([0, 1, 1, 0, 0, 0, 0])).decode()
    (session / "Decks.log").write_text(f"I 12:00:00 ### 快攻瞎\nI 12:00:00 # Deck ID: 10\nI 12:00:00 {standard}\nI 12:00:01 ### 狂野套牌\nI 12:00:01 {wild}\n", encoding="utf-8")
    found = decks(str(tmp_path))
    assert [(item["name"], item["standard"]) for item in found] == [("快攻瞎", True), ("狂野套牌", False)]
