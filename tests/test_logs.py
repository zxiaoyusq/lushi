from pathlib import Path
from lushi.logs import LogFollower


def session(root: Path, name="Hearthstone_2026_11_05_01_00_00") -> Path:
    target = root / "Logs" / name
    target.mkdir(parents=True)
    return target


CREATE = b"D 12:00:00 GameState.DebugPrintPower() - CREATE_GAME\n"


def test_partial_utf8_and_line_are_not_dropped_or_double_read(tmp_path):
    folder = session(tmp_path)
    path = folder / "Power.log"
    line = "D 12:00:00 GameState.DebugPrintGame() - PlayerID=1, PlayerName=测试玩家#1234\n".encode("utf-8")
    split = line.index("测".encode("utf-8")) + 1
    path.write_bytes(CREATE + line[:split])
    follower = LogFollower(str(tmp_path))
    assert follower.poll() == 1
    assert follower.parser.state.player_names == {}
    with path.open("ab") as stream:
        stream.write(line[split:])
    assert follower.poll() == 1
    assert follower.parser.state.player_names[1] == "测试玩家#1234"
    assert follower.poll() == 0


def test_new_session_resets_entity_state(tmp_path):
    old = session(tmp_path)
    (old / "Power.log").write_bytes(CREATE + b"D 12:00:00 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=99 CardID=OLD\n")
    follower = LogFollower(str(tmp_path))
    follower.poll()
    assert 99 in follower.parser.state.entities
    new = session(tmp_path, "Hearthstone_2026_11_05_02_00_00")
    (new / "Power.log").write_bytes(CREATE)
    follower.poll()
    assert 99 not in follower.parser.state.entities
    assert follower.generation == 2


def test_new_session_without_power_log_invalidates_old_match(tmp_path):
    old = session(tmp_path)
    (old / "Power.log").write_bytes(CREATE + b"D 12:00:00 GameState.DebugPrintOptions() - id=5\n")
    follower = LogFollower(str(tmp_path))
    follower.poll()
    assert follower.parser.state.options_valid
    session(tmp_path, "Hearthstone_2026_11_05_02_00_00")
    assert follower.poll() == 0
    assert not follower.parser.state.options_valid
    assert not follower.parser.state.created


def test_truncated_file_resets_decoder_and_state(tmp_path):
    folder = session(tmp_path)
    path = folder / "Power.log"
    path.write_bytes(CREATE + b"D 12:00:00 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=99 CardID=OLD\n" + b"unfinished line")
    follower = LogFollower(str(tmp_path))
    follower.poll()
    path.write_bytes(CREATE)
    follower.poll()
    assert 99 not in follower.parser.state.entities
    assert follower.buffer == ""
    assert follower.generation == 2


def test_missing_installation_is_read_only_and_empty(tmp_path):
    follower = LogFollower(str(tmp_path / "missing"))
    assert follower.poll() == 0
    assert not (tmp_path / "missing").exists()

