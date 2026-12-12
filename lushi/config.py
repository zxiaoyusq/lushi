from __future__ import annotations

import base64
import configparser
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

if getattr(sys, "frozen", False):
    RESOURCE_ROOT = Path(sys._MEIPASS) if sys.platform == "darwin" else Path(sys.executable).resolve().parent
else:
    RESOURCE_ROOT = Path(__file__).resolve().parent.parent
ROOT = Path.home() / "Library/Application Support/LushiLocal" if sys.platform == "darwin" else RESOURCE_ROOT
DATA = ROOT / "runtime"

CONSTRUCTED_MODES = {"casual": "休闲", "standard": "标准", "wild": "狂野"}
RANKED_FORMATS = {"standard": "FT_STANDARD", "wild": "FT_WILD"}
DECK_FORMATS = {"FT_STANDARD": 2, "FT_WILD": 1}
_LOG_SETTINGS = {"LogLevel": "1", "FilePrinting": "True", "ConsolePrinting": "False",
                 "ScreenPrinting": "False", "Verbose": "True"}


def native_backend() -> str:
    return "macos" if sys.platform == "darwin" else "windows"


def mac_install_root(install: str | Path) -> Path:
    path = Path(install).expanduser()
    return path.parent if path.name.casefold() == "hearthstone.app" else path


def _mac_game_exists(folder: Path) -> bool:
    return (folder / "Hearthstone.app/Contents/MacOS/Hearthstone").is_file()


def detect_install() -> str:
    if native_backend() == "macos":
        for applications in (Path("/Applications"), Path.home() / "Applications"):
            for folder in (applications / "Hearthstone", applications):
                if _mac_game_exists(folder):
                    return str(folder)
        return ""
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key in (r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Hearthstone",
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Hearthstone"):
                try:
                    with winreg.OpenKey(hive, key) as handle:
                        path = winreg.QueryValueEx(handle, "InstallLocation")[0]
                        if (Path(path) / "Hearthstone.exe").exists():
                            return path
                except OSError:
                    pass
    except ImportError:
        pass
    return ""


@dataclass
class Config:
    install_dir: str = ""
    deck_name: str = "快攻瞎"
    mode: str = "casual"
    arena_entries: int = 1
    arena_ticket_goal: int = 0
    arena_task_id: str = ""
    strategy: str = "aggro"
    max_games: int = 1
    action_delay: float = 1.3
    max_minutes: int = 60
    auto_focus: bool = False
    schedule_enabled: bool = False
    schedule_start: str = "20:00"
    schedule_end: str = "23:00"
    points: dict = field(default_factory=lambda: {
        "mode_menu": [0.714, 0.048], "next_decks": [0.58, 0.485],
        "end_turn": [0.784, 0.455], "hero_friendly": [0.5, 0.76],
        "hero_enemy": [0.5, 0.187], "hero_power": [0.586, 0.765],
        "board_drop": [0.59, 0.57], "hand_center": [0.48, 0.96],
        "board_friendly": [0.5, 0.575], "board_enemy": [0.5, 0.377],
    })
    backend: str = field(default_factory=native_backend)
    mumu_index: int = 0
    mumu_dir: str = ""

    def _validate_device_settings(self):
        if self.backend not in ("windows", "macos", "mumu"):
            raise ValueError("运行设备应为 Windows 客户端、macOS 客户端或 MuMu 模拟器")
        if type(self.mumu_index) is not int or self.mumu_index < 0:
            raise ValueError("MuMu 实例编号应为非负整数")
        if not isinstance(self.mumu_dir, str):
            raise ValueError("MuMu 安装目录应为路径或留空自动查找")

    def validate(self):
        self._validate_device_settings()
        if self.backend == "mumu" and self.mumu_dir and not Path(self.mumu_dir).is_dir():
            raise ValueError("请选择本机的 MuMu 安装目录，或留空自动查找")
        if self.backend == "windows" and not (Path(self.install_dir) / "Hearthstone.exe").is_file():
            raise ValueError("请选择包含 Hearthstone.exe 的炉石安装目录")
        if self.backend == "macos" and (not self.install_dir or not _mac_game_exists(mac_install_root(self.install_dir))):
            raise ValueError("请选择 Hearthstone.app 或包含它的炉石安装目录")
        if self.mode != "arena" and not self.deck_name.strip():
            raise ValueError("请填写所选模式下的卡组完整名称")
        if not 1 <= self.max_games <= 100:
            raise ValueError("运行局数应为 1–100")
        if not 1 <= self.max_minutes <= 1440:
            raise ValueError("运行分钟数应为 1–1440")
        if not 0.8 <= self.action_delay <= 8:
            raise ValueError("动作间隔应为 0.8–8 秒")
        if type(self.auto_focus) is not bool:
            raise ValueError("自动恢复前台设置必须为 true 或 false")
        if self.strategy not in ("aggro", "balanced"):
            raise ValueError("未知策略")
        if self.mode not in (*CONSTRUCTED_MODES, "arena"):
            raise ValueError("请选择休闲、标准、狂野或普通竞技场")
        if not isinstance(self.arena_entries, int) or not 0 <= self.arena_entries <= 10:
            raise ValueError("每次运行的竞技场入场上限应为 0–10 张通票")
        if type(self.arena_ticket_goal) is not int or not 0 <= self.arena_ticket_goal <= 10:
            raise ValueError("竞技场通票目标应为 0–10 的整数，0 表示按局数运行")
        if not isinstance(self.arena_task_id, str) or (self.arena_task_id and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.arena_task_id)):
            raise ValueError("竞技场任务编号只能包含字母、数字、下划线和连字符")
        if self.arena_ticket_goal:
            if self.mode != "arena" or not self.arena_task_id:
                raise ValueError("通票目标需要选择普通竞技场并创建任务编号")
        for value in (self.schedule_start, self.schedule_end):
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                raise ValueError("时段格式为 HH:MM")
        for name, point in self.points.items():
            if len(point) != 2 or not all(isinstance(v, (int, float)) and 0 < v < 1 for v in point):
                raise ValueError(f"无效坐标：{name}")

    def save(self, path=ROOT / "config.json"):
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    @classmethod
    def load(cls, path=ROOT / "config.json"):
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            config = cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__})
            config._validate_device_settings()
            config.points = {**cls().points, **config.points}
            return config
        return cls(install_dir=detect_install())


def in_schedule(start: str, end: str, now: datetime | None = None) -> bool:
    current = (now or datetime.now()).strftime("%H:%M")
    if start == end:
        return True
    return start <= current < end if start < end else current >= start or current < end


def latest_session(install: str) -> Path | None:
    if not install:
        return None
    root = mac_install_root(install) / "Logs"
    if not root.exists():
        return None
    sessions = [p for p in root.glob("Hearthstone_*") if p.is_dir()]
    return max(sessions, key=lambda p: p.name, default=root)


def decks(install: str) -> list[dict]:
    session = latest_session(install)
    if not session or not (session / "Decks.log").exists():
        return []
    found = {}
    name = ""
    deck_id = ""
    for line in (session / "Decks.log").read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.search(r"### (.+)$", line)
        if match:
            name = match[1].strip()
            deck_id = ""
        elif name and (identity := re.search(r"# Deck ID:\s*(\d+)\s*$", line)):
            deck_id = identity[1]
        elif name:
            code = line.split(" ", 2)[-1].strip()
            if re.fullmatch(r"AAE[A-Za-z0-9+/=]+", code):
                try:
                    # Deckstrings start with reserved byte, version, format.
                    fmt = base64.b64decode(code)[2]
                    found[deck_id or (name, fmt)] = {"name": name, "standard": fmt == 2, "format": fmt, "code": code}
                except (ValueError, IndexError):
                    pass
                name = ""
    return list(found.values())


def decks_for_mode(available, mode):
    allowed = {DECK_FORMATS[RANKED_FORMATS[mode]]} if mode in RANKED_FORMATS else {1, 2} if mode == "casual" else set()
    return [deck for deck in available if deck["format"] in allowed]


def log_config_path() -> Path:
    preferences = (Path.home() / "Library/Preferences" if native_backend() == "macos"
                   else Path(os.environ["LOCALAPPDATA"]))
    return preferences / "Blizzard/Hearthstone/log.config"


def _mac_logs_enabled(text: str, sections: tuple[str, ...]) -> bool:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read_string(text)
    try:
        return all(parser.getint(section, "LogLevel", fallback=0) == 1
                   and parser.getboolean(section, "FilePrinting", fallback=False)
                   and parser.getboolean(section, "Verbose", fallback=False) for section in sections)
    except ValueError:
        return False


def mac_log_setup_issue(install: str, mode: str) -> str:
    """检查本次启动是否加载了当前模式所需的日志设置。"""
    path = log_config_path()
    sections = ("Power", "Arena" if mode == "arena" else "Decks")
    try:
        with path.open(encoding="utf-8-sig") as stream:
            enabled = _mac_logs_enabled(stream.read(), sections)
            modified = datetime.fromtimestamp(os.fstat(stream.fileno()).st_mtime)
    except FileNotFoundError:
        enabled = False
    except (OSError, UnicodeError, configparser.Error, ValueError):
        return f"无法读取炉石日志设置，请检查 {path} 后重新启用游戏日志"
    if not enabled:
        return "请在控制台点击「启用游戏日志」，再完全退出并重新打开炉石"
    session = latest_session(install)
    if session is None:
        return "尚未找到炉石日志目录，请从战网启动游戏"
    if re.fullmatch(r"Hearthstone_\d{4}(?:_\d{2}){5}", session.name):
        configured_at = modified.strftime("Hearthstone_%Y_%m_%d_%H_%M_%S")
        if session.name < configured_at or (session.name == configured_at
                and not any((session / f"{section}.log").is_file() for section in sections)):
            return "当前炉石在日志配置前启动，请完全退出并重新打开炉石"
    elif not any((session / f"{section}.log").is_file() for section in (*sections, "Hearthstone")):
        # 旧布局直接在 Logs 下写入日志，空目录不能说明游戏已启动。
        return "尚未找到炉石会话日志，请从战网启动游戏"
    # 新会话可以在本局开始时才创建 Power.log，无需在大厅等待该文件出现。
    return ""


def enable_logs() -> Path:
    """Merge relevant sections, preserving other settings and a dated backup."""
    path = log_config_path()
    sections = ("Power", "Decks", "Arena")
    parser = configparser.ConfigParser(strict=False)
    parser.optionxform = str
    if path.exists():
        original = path.read_text(encoding="utf-8-sig")
        # macOS 会话检查依赖配置修改时间。已启用时保留原文件和用户的输出偏好。
        if native_backend() == "macos" and _mac_logs_enabled(original, sections):
            return path
        parser.read_string(original)
        backup = path.with_name("log.config." + datetime.now().strftime("%Y%m%d%H%M%S") + ".bak")
        backup.write_text(original, encoding="utf-8")
    for section in sections:
        if not parser.has_section(section):
            parser.add_section(section)
        for key, value in _LOG_SETTINGS.items():
            parser.set(section, key, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        parser.write(stream, space_around_delimiters=False)
    return path
