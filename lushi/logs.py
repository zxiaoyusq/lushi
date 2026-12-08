from __future__ import annotations
import codecs
import re
from pathlib import Path
from .config import latest_session
from .state import PowerParser


def queued_deck_code(session, state):
    """Match this game's CREATE_GAME with a same-session Finding Game With Deck block."""
    if (not session or not state.create_clock or state.previous_create_clock >= state.create_clock
            or state.game_type not in ("GT_CASUAL", "GT_RANKED")):
        return ""
    try:
        with (session / "Decks.log").open(encoding="utf-8-sig", errors="replace") as stream:
            found, clock, last = "", "", ""
            for line in stream:
                parts = line.rstrip().split(" ", 2)
                if len(parts) != 3:
                    continue
                _, stamp, message = parts
                if message == "Finding Game With Deck:":
                    if last and stamp < last:
                        return ""  # Clock-only blocks on multiple days are ambiguous.
                    last = stamp
                    clock = stamp if state.previous_create_clock < stamp <= state.create_clock else ""
                    if clock:
                        found = ""
                elif clock and stamp == clock and re.fullmatch(r"AAE[A-Za-z0-9+/=]+", message):
                    found, clock = message, ""
                elif stamp != clock or not message.startswith(("### ", "# Deck ID:")):
                    clock = ""
            return found
    except OSError:
        return ""


def client_data_version(session: Path | None) -> int | None:
    """Read the game's data marker, independently of the Unity executable version."""
    if not session:
        return None
    try:
        with (session / "Hearthstone.log").open("rb") as stream:
            header = stream.read(96 * 1024)
    except OSError:
        return None
    match = re.search(rb"BattleNet version:[^\r\n]*?\bData\s*=\s*(\d+)\b", header)
    return int(match[1]) if match else None


class LogFollower:
    """Incremental UTF-8 decoder; handles half lines, log rotation and truncation."""
    def __init__(self, install: str):
        self.install = install
        self.path: Path | None = None
        self.offset = 0
        self.buffer = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.parser = PowerParser()
        self.generation = 0
        self.mtime = 0.0
        self.file_identity = None

    def _reset(self, path):
        self.path, self.offset, self.buffer = path, 0, ""
        self.decoder.reset()
        self.parser = PowerParser()
        self.generation += 1
        self.mtime = 0.0
        self.file_identity = None

    def poll(self) -> int:
        session = latest_session(self.install)
        path = session / "Power.log" if session else None
        # The new session starts at the main menu, often before Power.log exists.
        # Invalidate the previous game's actions immediately, not on first match.
        if path != self.path:
            self._reset(path)
        if not path or not path.exists():
            return 0
        stat = path.stat()
        identity = (stat.st_dev, stat.st_ino)
        if stat.st_size < self.offset or (self.file_identity is not None and identity != self.file_identity):
            self._reset(path)
        self.file_identity = identity
        self.mtime = stat.st_mtime
        with path.open("rb") as stream:
            stream.seek(self.offset)
            data = stream.read()
            self.offset = stream.tell()
        self.buffer += self.decoder.decode(data)
        lines = self.buffer.split("\n")
        self.buffer = lines.pop()
        for line in lines:
            self.parser.feed(line.rstrip("\r"))
        return len(lines)
