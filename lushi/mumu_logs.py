"""Read the selected MuMu instance's Android Hearthstone logs through its bound ADB connection."""
from __future__ import annotations

import configparser
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

from .config import DATA
from .logs import LogFollower


_FILES = "/sdcard/Android/data/com.blizzard.wtcg.hearthstone/files"
_LOGS = _FILES + "/Logs"
_SESSION = re.compile(r"Hearthstone_[0-9]{4}(?:_[0-9]{2}){5}\Z")
_SESSION_GLOB = "Hearthstone_[0-9][0-9][0-9][0-9]" + "_[0-9][0-9]" * 5
_NAMES = ("Power.log", "Decks.log", "Arena.log", "Hearthstone.log")
_CHUNK = 4 * 1024 * 1024
_SETTINGS = {"LogLevel": "1", "FilePrinting": "True", "ConsolePrinting": "False",
             "ScreenPrinting": "False", "Verbose": "True"}
_SECTIONS = ("Power", "Decks", "Arena")
_LOCKS: dict[Path, threading.Lock] = {}


def mirror_install_dir(index: int, data_root: Path = DATA) -> Path:
    if type(index) is not int or index < 0:
        raise ValueError("MuMu 实例编号无效")
    return Path(data_root) / "mumu" / f"instance-{index}"


@contextmanager
def _locked(root: Path):
    # GUI deck refreshes and the running engine can sync the same instance from different processes.
    with _LOCKS.setdefault(root.resolve(), threading.Lock()):
        root.mkdir(parents=True, exist_ok=True)
        with (root / ".mirror.lock").open("a+b") as handle:
            if os.name == "nt":
                import msvcrt
                if handle.seek(0, 2) == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def _replacement(path: Path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            yield stream
            stream.close()
            temp.replace(path)
        finally:
            stream.close()
            temp.unlink(missing_ok=True)


@dataclass(frozen=True)
class _Stamp:
    identity: str
    size: int
    modified: str

    def record(self):
        return [self.identity, self.size, self.modified]


class _Rotated(RuntimeError):
    """A session or file changed during the transfer; obtain a new device snapshot before using it."""


def _parse_snapshot(report):
    lines = report.splitlines()
    if len(lines) < 2 or not re.fullmatch(r"[0-9]+:[0-9]+", lines[0]):
        raise RuntimeError("MuMu 返回的炉石日志目录信息无效")
    latest = lines[1]
    if latest != "-" and not _SESSION.fullmatch(latest):
        raise RuntimeError("MuMu 返回的炉石日志会话无效")
    files = {}
    for line in lines[2:]:
        parts = line.split("|")
        if len(parts) != 4 or not parts[0].startswith(_LOGS + "/"):
            raise RuntimeError("MuMu 返回的炉石日志信息无效")
        key = parts[0][len(_LOGS) + 1:]
        names = key.split("/")
        if (len(names) != 2 or not _SESSION.fullmatch(names[0]) or names[1] not in _NAMES
                or names[0] > latest or (names[0] != latest and names[1] != "Arena.log") or key in files
                or not re.fullmatch(r"[0-9]+:[0-9]+", parts[1]) or not re.fullmatch(r"[0-9]+", parts[2])
                or not parts[3]):
            raise RuntimeError("MuMu 返回的炉石日志清单与当前会话不符")
        files[key] = _Stamp(parts[1], int(parts[2]), parts[3])
    return lines[0], (None if latest == "-" else latest), files


def _config(content):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(content.decode("utf-8-sig"))
    except (UnicodeError, configparser.Error) as exc:
        raise ValueError("模拟器已有的 log.config 格式无法解析，请检查原文件") from exc
    return parser


def _configured(parser, sections):
    return all(parser.get(section, "FilePrinting", fallback="").lower() == "true"
               and parser.get(section, "Verbose", fallback="").lower() == "true"
               and parser.get(section, "LogLevel", fallback="") == "1" for section in sections)


class MuMuLogs:
    def __init__(self, device, data_root=DATA):
        if device.package != "com.blizzard.wtcg.hearthstone":
            raise ValueError("当前 MuMu 设备未绑定至炉石传说")
        self.device = device
        self.install_dir = mirror_install_dir(device.instance.index, data_root)

    def _snapshot(self):
        # Keep old Arena receipts for an interrupted ticket task, and only expose the newest Power log.
        script = f'''set -e
root="$1"
[ "$(cat /proc/sys/kernel/random/boot_id)" = "$2" ] || exit 1
[ -d "$root" ] && [ -r "$root" ] && [ -x "$root" ] || exit 1
toybox stat -c '%d:%i' "$root/.."
last=''
set --
for d in "$root"/{_SESSION_GLOB}; do
    [ -d "$d" ] || continue
    last="$d"
    if [ -f "$d/Arena.log" ]; then set -- "$@" "$d/Arena.log"; fi
done
if [ -z "$last" ]; then echo -; exit 0; fi
[ -r "$last" ] && [ -x "$last" ] || exit 1
echo "${{last##*/}}"
for name in Power.log Decks.log Hearthstone.log; do
    if [ -f "$last/$name" ]; then set -- "$@" "$last/$name"; fi
done
if [ "$#" -gt 0 ]; then toybox stat -c '%n|%d:%i|%s|%y' "$@"; fi'''
        try:
            result = self.device.shell("sh", "-c", script, "sh", _LOGS, self.device.boot_id)
        except (OSError, RuntimeError) as exc:
            raise RuntimeError(f"无法读取 MuMu 炉石日志目录，请确认所选实例已启动炉石。{exc}") from exc
        return _parse_snapshot(result)

    def _range(self, key, stamp, offset, length):
        # A file that rotates during dd must not contribute bytes to its predecessor's parser state.
        script = '''set -e
verify() { [ "$(toybox stat -c '%d:%i' "$1")" = "$2" ] && [ "$(toybox stat -c '%s' "$1")" -ge "$3" ]; }
verify "$1" "$2" "$3"
toybox dd "if=$1" bs=65536 iflag=skip_bytes,count_bytes "skip=$4" "count=$5" status=none
verify "$1" "$2" "$3"'''
        try:
            result = self.device.exec_out("sh", "-c", script, "sh", _LOGS + "/" + key, stamp.identity,
                                          str(stamp.size), str(offset), str(length), timeout=30)
        except RuntimeError as exc:
            raise _Rotated("读取 MuMu 炉石日志期间设备断开或文件发生变化") from exc
        if len(result) != length:
            raise _Rotated("模拟器的炉石日志在读取时发生变化，请重新同步")
        return result

    def _version_line(self, key):
        script = '''toybox grep -m 1 'BattleNet version:' "$1"; s=$?; [ "$s" -eq 1 ] || exit "$s"'''
        return self.device.shell_bytes("sh", "-c", script, "sh", _LOGS + "/" + key)

    def _copy(self, key, path, stamp, previous):
        if path.name == "Hearthstone.log":
            # The strategy library needs only this version marker from the otherwise unrelated startup log.
            cached = path.read_bytes() if path.is_file() else None
            if cached is not None and previous and previous[0] == stamp.identity and (
                    previous == stamp.record() or (cached and previous[1] < stamp.size)):
                return
            data = self._version_line(key)
            if data != cached:
                with _replacement(path) as stream:
                    stream.write(data)
            return

        local = path.stat().st_size if path.is_file() else -1
        resume = (isinstance(previous, list) and len(previous) == 3 and previous[0] == stamp.identity
                  and previous[1] == local and 0 <= local <= stamp.size)
        if resume and previous == stamp.record():
            return
        if resume and local == stamp.size:
            resume = False  # Same length and a different mtime can mean a complete rewrite in place.
        if resume and local:
            # Detect truncate-and-regrow on the same inode between polls before appending its new suffix.
            length = min(local, 128)
            with path.open("rb") as stream:
                stream.seek(local - length)
                resume = stream.read(length) == self._range(key, stamp, local - length, length)
        offset = local if resume else 0
        with (path.open("ab") if resume else _replacement(path)) as stream:
            while offset < stamp.size:
                length = min(_CHUNK, stamp.size - offset)
                stream.write(self._range(key, stamp, offset, length))
                offset += length

    def _retire(self):
        from .arena_task import ArenaInputLock

        root = self.install_dir
        logs, state, tasks = root / "Logs", root / "arena-state.json", root / "arena-tasks"
        if not any(path.exists() for path in (logs, state, tasks)):
            return
        try:
            lock = ArenaInputLock(root)
        except RuntimeError as exc:
            raise RuntimeError("MuMu 实例或日志会话已变更，请先停止当前竞技场任务，再连接该实例") from exc
        try:
            # The permanent lock stays at the same address while all old task data leaves the active directory.
            paths = [p for p in (logs, state) if p.exists()]
            paths.extend(p for p in tasks.iterdir() if p.name != ".active.lock")
            if paths:
                archive = root / ("previous-" + uuid.uuid4().hex)
                for path in paths:
                    target = archive / path.relative_to(root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    path.rename(target)
        finally:
            lock.close()

    def require_current_arena_task(self, task_id):
        from .arena_task import task_path

        name = task_path(task_id, self.install_dir).name
        if any(self.install_dir.glob(f"previous-*/arena-tasks/{name}")):
            raise RuntimeError("该通票任务属于此前的 MuMu 实例或会话，原账本已保留。请为当前实例新建通票任务")

    def sync(self) -> Path | None:
        """Refresh the live session. A failed device read raises before the engine may consume the cache."""
        with _locked(self.install_dir):
            try:
                return self._sync_once()
            except _Rotated:
                return self._sync_once()

    def _sync_once(self):
        directory_id, session, files = self._snapshot()
        # Android may give the same external-storage filesystem a different device number after reboot.
        identity = [self.device.instance.created_timestamp, directory_id.split(":")[1]]
        root = self.install_dir / "Logs"
        index = self.install_dir / ".mirror.json"
        try:
            previous = json.loads(index.read_text(encoding="utf-8"))
        except (FileNotFoundError, UnicodeError, ValueError):
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        old_session = previous.get("session") or ""
        if previous.get("identity") != identity or old_session > (session or ""):
            # The VM may have been recreated, or its clock or snapshot restored. Retire only this managed cache.
            self._retire()
            previous = {}
        root.mkdir(exist_ok=True)
        current = root / session if session else None
        if current:
            current.mkdir(exist_ok=True)
        old_files = previous.get("files", {})
        for key, stamp in files.items():
            path = root / key
            path.parent.mkdir(exist_ok=True)
            self._copy(key, path, stamp, old_files.get(key))
        if current:
            for name in _NAMES:
                if session + "/" + name not in files:
                    (current / name).unlink(missing_ok=True)
        record = {"identity": identity, "session": session, "files": {k: v.record() for k, v in files.items()}}
        if record != previous:
            # A large first transfer can span an entire game restart. Never publish that old match for input.
            root_after, session_after, after = self._snapshot()
            if root_after != directory_id or session_after != session or after.keys() != files.keys() or any(
                    after[k].identity != v.identity or after[k].size < v.size
                    or (after[k].size == v.size and after[k].modified != v.modified) for k, v in files.items()):
                raise _Rotated("MuMu 炉石日志会话在同步期间发生变化")
            with _replacement(index) as stream:
                stream.write(json.dumps(record).encode("utf-8"))
        return current

    def _read_config(self):
        script = '''set -e
cd "$1"
if [ -f log.config ]; then
    [ "$(toybox stat -c '%s' log.config)" -le 262144 ]
    printf 'present\\n'; cat log.config
elif [ ! -e log.config ]; then printf 'missing\\n'; else exit 1; fi'''
        raw = self.device.shell_bytes("sh", "-c", script, "sh", _FILES)
        status, sep, content = raw.partition(b"\n")
        if sep != b"\n" or status not in (b"present", b"missing"):
            raise RuntimeError("无法检查模拟器的炉石日志配置")
        return content if status == b"present" else None

    def enable_logs(self) -> str:
        """Enable official game log output, keep unrelated sections and back up the original on the VM."""
        with _locked(self.install_dir):
            original = self._read_config()
            parser = _config(original or b"")
            if not _configured(parser, _SECTIONS):
                for section in _SECTIONS:
                    if not parser.has_section(section):
                        parser.add_section(section)
                    for key, value in _SETTINGS.items():
                        parser.set(section, key, value)
                content = io.StringIO()
                parser.write(content, space_around_delimiters=False)
                guard = hashlib.sha256(original).hexdigest() if original is not None else "missing"
                script = '''set -e
cd "$1"
tmp="log.config.lushi-$3.tmp"
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
if [ "$2" = missing ]; then [ ! -e log.config ]; else
    hash=$(toybox sha256sum log.config); [ "${hash%% *}" = "$2" ]; cp log.config "log.config.lushi-$3.bak"
fi
mv -f "$tmp" log.config'''
                self.device.shell_bytes("sh", "-c", script, "sh", _FILES, guard, uuid.uuid4().hex,
                                        data=content.getvalue().encode("utf-8"))
        return _FILES + "/log.config"

    def require_enabled(self, mode=None):
        sections = _SECTIONS if mode is None else ("Power", "Arena" if mode == "arena" else "Decks")
        if not _configured(_config(self._read_config() or b""), sections):
            raise RuntimeError("请在设置中启用模拟器游戏日志，再重新启动 MuMu 内的炉石")
        session = self.sync()
        modified_session = self.device.shell("toybox", "date", "-r", _FILES + "/log.config", "+Hearthstone_%Y_%m_%d_%H_%M_%S").strip()
        if not _SESSION.fullmatch(modified_session):
            raise RuntimeError("无法核对模拟器日志配置生效时间")
        if (session is None or session.name < modified_session or (session.name == modified_session
                and not any((session / (section + ".log")).is_file() for section in sections))):
            raise RuntimeError("请重新启动 MuMu 内的炉石，使当前游戏日志配置生效")


class MuMuLogFollower(LogFollower):
    def __init__(self, mirror):
        super().__init__(str(mirror.install_dir))
        self.mirror = mirror

    def poll(self):
        session = self.mirror.sync()
        if self.file_identity is not None and session and self.path == session / "Power.log" and not self.path.exists():
            self._reset(self.path)
        return super().poll()
