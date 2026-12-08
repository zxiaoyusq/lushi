from concurrent.futures import ThreadPoolExecutor
import hashlib
from types import SimpleNamespace

import pytest

from lushi.config import decks, latest_session
from lushi.logs import client_data_version
from lushi.mumu_logs import MuMuLogFollower, MuMuLogs, _LOGS, _parse_snapshot, mirror_install_dir


FIRST = "Hearthstone_2026_12_01_22_46_36"
SECOND = "Hearthstone_2026_12_01_23_03_12"
CREATE = b"D 12:00:00 GameState.DebugPrintPower() - CREATE_GAME\n"
OPTIONS = b"D 12:00:00 GameState.DebugPrintOptions() - id=5\n"
MARKER = b"I 23:03:12 Hearthstone.Bnet() - BattleNet version: Product = 37.0.0.0, Data = 37003\n"


class Guest:
    package = "com.blizzard.wtcg.hearthstone"
    boot_id = "test-bind"

    def __init__(self, index=0):
        self.instance = SimpleNamespace(index=index, created_timestamp=1)
        self.session = FIRST
        self.root_id = "2083:42"
        self.files = {}
        self.ranges = []
        self.fail_read = False
        self.disconnected = False
        self.config = None
        self.writes = []
        self.config_time = FIRST

    def put(self, name, data, *, session=None, inode=25):
        key = (session or self.session) + "/" + name
        previous = self.files.get(key)
        revision = previous[2] + 1 if previous else 1
        self.files[key] = (data, f"2083:{inode}", revision)

    def shell(self, *args):
        if self.disconnected:
            raise RuntimeError("device offline")
        if args[:2] == ("toybox", "date"):
            return self.config_time
        assert args[-2:] == (_LOGS, self.boot_id)
        rows = [self.root_id, self.session or "-"]
        for key, (data, inode, revision) in self.files.items():
            session, name = key.split("/")
            if self.session and session <= self.session and (session == self.session or name == "Arena.log"):
                rows.append(f"{_LOGS}/{key}|{inode}|{len(data)}|2026-12-01 23:03:{revision:02d}.123456789 +0800")
        return "\n".join(rows)

    def exec_out(self, *args, timeout):
        key = args[4][len(_LOGS) + 1:]
        content, inode, _ = self.files[key]
        assert inode == args[5] and len(content) == int(args[6])
        offset, size = map(int, args[-2:])
        self.ranges.append((key, offset, size))
        data = content[offset:offset + size]
        return data[:-1] if self.fail_read else data

    def shell_bytes(self, *args, data=None):
        if data is not None:
            assert args[5] == (hashlib.sha256(self.config).hexdigest() if self.config is not None else "missing")
            self.writes.append((self.config, data))
            self.config = data
            return b""
        if "toybox grep" in args[2]:
            content = self.files[args[-1][len(_LOGS) + 1:]][0]
            return next((line for line in content.splitlines(keepends=True) if b"BattleNet version:" in line), b"")
        return b"present\n" + self.config if self.config is not None else b"missing\n"


def test_syncs_byte_ranges_across_partial_utf8_and_reuses_durable_cursor(tmp_path):
    guest = Guest()
    mirror = MuMuLogs(guest, tmp_path)
    follower = MuMuLogFollower(mirror)
    player = "D 12:00:00 GameState.DebugPrintGame() - PlayerID=1, PlayerName=测试\n".encode()
    split = player.index("测".encode()) + 1
    initial = CREATE * 25 + player[:split]
    guest.put("Power.log", initial)
    assert follower.poll() == 25
    assert not follower.parser.state.player_names
    guest.ranges.clear()
    assert MuMuLogs(guest, tmp_path).sync() == mirror.install_dir / "Logs" / FIRST
    assert guest.ranges == []
    guest.put("Power.log", initial + player[split:])
    assert follower.poll() == 1
    assert follower.parser.state.player_names[1] == "测试"
    assert all(offset > 0 for _, offset, _ in guest.ranges)
    assert follower.poll() == 0
    assert follower.generation == 1


def test_truncation_regrowth_inode_rotation_and_disappearance_reset_old_actions(tmp_path):
    guest = Guest()
    guest.put("Power.log", CREATE + OPTIONS)
    follower = MuMuLogFollower(MuMuLogs(guest, tmp_path))
    follower.poll()
    assert follower.parser.state.options_valid
    replacement = CREATE + b"x" * 200 + b"\n"
    guest.put("Power.log", replacement)
    follower.poll()
    assert not follower.parser.state.options_valid and follower.generation == 2
    guest.put("Power.log", CREATE + OPTIONS, inode=33)
    follower.poll()
    assert follower.parser.state.options_valid and follower.generation == 3
    guest.files.clear()
    assert follower.poll() == 0
    assert not follower.parser.state.created and follower.generation == 4


def test_current_session_is_created_before_power_and_history_preserves_arena(tmp_path):
    guest = Guest()
    guest.put("Power.log", CREATE + OPTIONS)
    guest.put("Arena.log", b"begin receipt\n")
    mirror = MuMuLogs(guest, tmp_path)
    follower = MuMuLogFollower(mirror)
    follower.poll()
    guest.session = SECOND
    guest.put("Arena.log", b"begin receipt\nconfirmed\n", session=FIRST)
    guest.put("Hearthstone.log", b"unrelated info\n" + MARKER + b"other info\n")
    guest.put("Decks.log", b"D 12:00:00 ### Mobile Deck\nD 12:00:00 # Deck ID: 18\nD 12:00:00 AAECAAA=\n")
    assert follower.poll() == 0
    assert not follower.parser.state.options_valid
    session = latest_session(str(mirror.install_dir))
    assert session.name == SECOND and (session / "Hearthstone.log").read_bytes() == MARKER
    assert client_data_version(session) == 37003
    assert [d["name"] for d in decks(str(mirror.install_dir))] == ["Mobile Deck"]
    assert (session.parent / FIRST / "Arena.log").read_bytes().endswith(b"confirmed\n")


def test_restarts_while_downloading_do_not_publish_an_old_power_log(tmp_path):
    class Restarting(Guest):
        def exec_out(self, *args, timeout):
            result = super().exec_out(*args, timeout=timeout)
            self.session = SECOND
            return result

    guest = Restarting()
    guest.put("Power.log", CREATE + OPTIONS)
    follower = MuMuLogFollower(MuMuLogs(guest, tmp_path))
    assert follower.poll() == 0
    assert follower.path.parent.name == SECOND
    assert not follower.parser.state.options_valid


@pytest.mark.parametrize("clear", ["recreated", "restored-clock", "no-remote-sessions"])
def test_recreated_or_restored_instances_never_serve_a_previous_current_session(tmp_path, clear):
    guest = Guest()
    guest.session = SECOND
    guest.put("Power.log", CREATE + OPTIONS)
    mirror = MuMuLogs(guest, tmp_path)
    follower = MuMuLogFollower(mirror)
    follower.poll()
    guest.files.clear()
    if clear == "recreated":
        guest.instance.created_timestamp += 1
    else:
        guest.session = FIRST if clear == "restored-clock" else None
    assert follower.poll() == 0
    assert not follower.parser.state.options_valid
    assert not list((mirror.install_dir / "Logs").glob("*/Power.log"))
    assert list(mirror.install_dir.glob("previous-*/Logs/*/Power.log"))
    assert MuMuLogs(Guest(3), tmp_path).install_dir != mirror.install_dir


def test_failed_read_throws_and_next_sync_restarts_from_valid_bytes(tmp_path):
    guest = Guest()
    guest.put("Power.log", CREATE)
    mirror = MuMuLogs(guest, tmp_path)
    follower = MuMuLogFollower(mirror)
    follower.poll()
    guest.put("Power.log", CREATE + OPTIONS)
    guest.fail_read = True
    with pytest.raises(RuntimeError, match="读取时发生变化"):
        follower.poll()
    assert not follower.parser.state.options_valid
    guest.fail_read = False
    assert follower.poll() == 1 and follower.parser.state.options_valid
    guest.disconnected = True
    with pytest.raises(RuntimeError, match="无法读取 MuMu"):
        follower.poll()


def test_replacement_never_reuses_old_arena_budget_or_moves_a_live_tasks_files(tmp_path):
    from lushi.arena_task import ArenaInputLock

    guest = Guest()
    mirror = MuMuLogs(guest, tmp_path)
    guest.put("Arena.log", b"old match receipt\n")
    mirror.sync()
    old = mirror.install_dir / "arena-state.json"
    old.write_text("old draft")
    lock = ArenaInputLock(mirror.install_dir)
    ledger = mirror.install_dir / "arena-tasks" / "old.json"
    ledger.write_text("old accounting")
    guest.instance.created_timestamp += 1
    try:
        with pytest.raises(RuntimeError, match="停止当前竞技场任务"):
            mirror.sync()
        assert old.is_file() and ledger.is_file() and not list(mirror.install_dir.glob("previous-*"))
    finally:
        lock.close()
    mirror.sync()
    assert not old.exists() and not ledger.exists()
    archive, = mirror.install_dir.glob("previous-*")
    assert (archive / "arena-state.json").read_text() == "old draft"
    assert (archive / "arena-tasks" / "old.json").read_text() == "old accounting"
    with pytest.raises(RuntimeError, match="原账本已保留"):
        mirror.require_current_arena_task("old")
    mirror.require_current_arena_task("new")


def test_guest_mount_number_change_does_not_retire_an_installed_instances_ledger(tmp_path):
    guest = Guest()
    mirror = MuMuLogs(guest, tmp_path)
    mirror.sync()
    state = mirror.install_dir / "arena-state.json"
    state.write_text("draft")
    guest.root_id = "2086:42"
    mirror.sync()
    assert state.read_text() == "draft"


def test_concurrent_refresh_does_not_duplicate_records(tmp_path):
    guest = Guest()
    guest.put("Power.log", CREATE + OPTIONS)
    with ThreadPoolExecutor(max_workers=4) as workers:
        sessions = list(workers.map(lambda _: MuMuLogs(guest, tmp_path).sync(), range(8)))
    assert len(set(sessions)) == 1
    assert (sessions[0] / "Power.log").read_bytes() == CREATE + OPTIONS
    assert len(guest.ranges) == 1


def test_deck_refresh_during_live_power_appends_keeps_the_same_generation(tmp_path):
    guest = Guest()
    ui = MuMuLogs(guest, tmp_path)
    follower = MuMuLogFollower(MuMuLogs(guest, tmp_path))
    data = CREATE
    guest.put("Power.log", data)
    assert follower.poll() == 1
    for turn in range(1, 8):
        data += f"D 12:00:00 GameState.DebugPrintOptions() - id={turn}\n".encode()
        guest.put("Power.log", data)
        ui.sync()
        assert follower.poll() == 1
        assert follower.generation == 1 and follower.parser.state.options_id == turn


def test_configuration_merge_backup_idempotence_and_restart_boundary(tmp_path):
    guest = Guest()
    mirror = MuMuLogs(guest, tmp_path)
    with pytest.raises(RuntimeError, match="启用模拟器游戏日志"):
        mirror.require_enabled("casual")
    guest.config = b"[Existing]\nCustom=left%as-is\n[Power]\nLogLevel=0\n"
    original = guest.config
    assert mirror.enable_logs().endswith("/files/log.config")
    assert b"Custom=left%as-is" in guest.config and b"[Arena]" in guest.config
    mirror.enable_logs()
    assert guest.writes == [(original, guest.config)]
    guest.config_time = SECOND
    with pytest.raises(RuntimeError, match="重新启动"):
        mirror.require_enabled("arena")
    guest.session = SECOND
    with pytest.raises(RuntimeError, match="重新启动"):
        mirror.require_enabled("standard")
    guest.put("Decks.log", b"")  # Logging is already active even if launch and write share a second.
    mirror.require_enabled("standard")
    guest.config_time = FIRST
    mirror.require_enabled("arena")


def test_unparseable_config_is_left_intact(tmp_path):
    guest = Guest()
    guest.config = b"invalid contents outside any section\n"
    with pytest.raises(ValueError, match="无法解析"):
        MuMuLogs(guest, tmp_path).enable_logs()
    assert not guest.writes


@pytest.mark.parametrize("name", ["../Power.log", "Login.log", "Decks.log/Power.log"])
def test_only_expected_gameplay_log_names_reach_the_mirror(name):
    with pytest.raises(RuntimeError, match="清单"):
        _parse_snapshot(f"2083:42\n{SECOND}\n{_LOGS}/{SECOND}/{name}|2083:1|5|stamp")


@pytest.mark.parametrize("index", [-1, True, "../old"])
def test_invalid_instance_index_is_not_a_cache_path(index, tmp_path):
    with pytest.raises(ValueError):
        mirror_install_dir(index, tmp_path)
