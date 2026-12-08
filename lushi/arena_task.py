"""Durable accounting for an explicitly requested Arena ticket task.

A reserved click is not a spent ticket. Only a fresh Arena OnBegin receipt can
confirm it, and an unresolved reservation survives restarts without another click.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import uuid

from .config import DATA, mac_install_root


_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_BEGIN = re.compile(r"DraftManager\.OnBegin - Got new draft deck with ID:\s*(\d+)\b")
_DECK = re.compile(r"DraftManager\.OnChoicesAndContents - Draft Deck ID:\s*(\d+)\b")
_MODE = re.compile(r"SetDraftMode - ([A-Z_]+)\b")


def task_path(task_id: str, data_root: Path | None = None) -> Path:
    if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
        raise ValueError("竞技场通票任务编号无效")
    return (Path(data_root) if data_root is not None else DATA) / "arena-tasks" / (task_id + ".json")


def _validate(raw, task_id):
    if (not isinstance(raw, dict) or raw.get("version") != 1 or raw.get("task_id") != task_id
            or type(raw.get("target")) is not int or not 1 <= raw["target"] <= 10
            or type(raw.get("completed")) is not bool):
        raise ValueError("竞技场通票账本格式错误，不能重新扣票")
    baseline, entries, pending = raw.get("baseline_ids"), raw.get("entries"), raw.get("pending")
    if (not isinstance(baseline, list) or not all(isinstance(x, str) and x.isascii() and x.isdigit() for x in baseline)
            or not isinstance(entries, list) or len(entries) > raw["target"]):
        raise ValueError("竞技场通票账本计数错误，不能重新扣票")
    seen = set(baseline)
    for entry in entries:
        if (not isinstance(entry, dict) or not isinstance(entry.get("draft_id"), str)
                or not entry["draft_id"].isascii() or not entry["draft_id"].isdigit()
                or entry["draft_id"] in seen or type(entry.get("tickets_before")) is not int
                or entry["tickets_before"] < 1 or entry.get("payment") != "existing_ticket"
                or not isinstance(entry.get("receipt"), dict)
                or not isinstance(entry["receipt"].get("session"), str)
                or type(entry["receipt"].get("line")) is not int or entry["receipt"]["line"] < 1
                or "tickets_after" not in entry
                or (entry["tickets_after"] is not None and (type(entry["tickets_after"]) is not int
                                                           or entry["tickets_after"] < 0))):
            raise ValueError("竞技场通票账本入场回执错误，不能重新扣票")
        seen.add(entry["draft_id"])
    if pending is not None and (not isinstance(pending, dict)
            or type(pending.get("tickets_before")) is not int or pending["tickets_before"] < 1
            or pending.get("payment") != "existing_ticket" or not pending.get("reservation_id")
            or len(entries) >= raw["target"]):
        raise ValueError("竞技场通票账本待确认记录错误，不能重新扣票")
    if raw["completed"] and (pending is not None or len(entries) != raw["target"]):
        raise ValueError("竞技场通票账本完成状态错误")
    return raw


def _progress(data):
    return {"task_id": data["task_id"], "target": data["target"],
            "confirmed": len(data["entries"]), "pending": data["pending"] is not None,
            "completed": data["completed"]}


def read_task_progress(task_id: str, data_root: Path | None = None) -> dict | None:
    """Read public progress without acquiring the runner's exclusive lock."""
    path = task_path(task_id, data_root)
    if not path.exists():
        return None
    try:
        return _progress(_validate(json.loads(path.read_text(encoding="utf-8")), task_id))
    except (OSError, ValueError, TypeError) as error:
        raise ValueError("无法读取竞技场通票账本，已禁止重新开始扣票") from error


def _scan(install_dir: str):
    root = mac_install_root(install_dir) / "Logs"
    paths = sorted(root.glob("Hearthstone_*/Arena.log"))
    if (root / "Arena.log").is_file():
        paths.insert(0, root / "Arena.log")
    ids, begins, latest_mode = set(), {}, None
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as error:
            raise RuntimeError("无法读取竞技场入场日志，已暂停通票操作") from error
        for line_number, line in enumerate(lines, 1):
            receipt = {"session": path.parent.name, "line": line_number}
            match = _BEGIN.search(line)
            if match:
                ids.add(match[1])
                begins.setdefault(match[1], receipt)
            match = _DECK.search(line)
            if match:
                ids.add(match[1])
            match = _MODE.search(line)
            if match:
                latest_mode = {**receipt, "mode": match[1]}
    return {"ids": ids, "begins": begins, "latest_mode": latest_mode, "has_log": bool(paths)}


def _after(event, receipt):
    return (event["session"], event["line"]) > (receipt["session"], receipt["line"])


class ArenaInputLock:
    """One Arena controller, irrespective of its task or session-limit mode."""

    def __init__(self, data_root: Path | None = None):
        directory = (Path(data_root) if data_root is not None else DATA) / "arena-tasks"
        directory.mkdir(parents=True, exist_ok=True)
        self._stream = None
        stream = (directory / ".active.lock").open("a+b")
        try:
            if stream.seek(0, 2) == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            stream.close()
            raise RuntimeError("已有竞技场控制器在另一个进程运行，已禁止同时扣票") from error
        self._stream = stream

    def close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            finally:
                stream.close()


class ArenaTicketTask:
    """One task has one live runner; OS file locks are released on process exit."""

    def __init__(self, install_dir: str, task_id: str, target: int, data_root: Path | None = None):
        if type(target) is not int or not 1 <= target <= 10:
            raise ValueError("竞技场通票任务目标应为 1–10 张")
        self.install_dir = install_dir
        self.path = task_path(task_id, data_root)
        self._lock = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._acquire()
        try:
            if self.path.exists():
                self.data = _validate(json.loads(self.path.read_text(encoding="utf-8")), task_id)
                if self.data["target"] != target:
                    raise ValueError("已有通票任务的目标不能改变；请续跑原任务或明确新建任务")
            else:
                snapshot = _scan(install_dir)
                self.data = {"version": 1, "task_id": task_id, "target": target,
                             "created_at": self._now(), "baseline_ids": sorted(snapshot["ids"]),
                             "entries": [], "pending": None, "completed": False}
                self._save()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _acquire(self):
        self._lock = ArenaInputLock(self.path.parent.parent)

    def close(self):
        lock, self._lock = self._lock, None
        if lock is not None:
            lock.close()

    def _save(self):
        if self._lock is None:
            raise RuntimeError("竞技场通票任务已关闭")
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(self.data, ensure_ascii=False, indent=2))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.path)

    def progress(self):
        return _progress(self.data)

    def reconcile(self):
        if self._lock is None:
            raise RuntimeError("竞技场通票任务已关闭")
        snapshot = _scan(self.install_dir)
        if self.data["completed"]:
            return snapshot
        known = set(self.data["baseline_ids"]) | {x["draft_id"] for x in self.data["entries"]}
        fresh = [(draft_id, receipt) for draft_id, receipt in snapshot["begins"].items() if draft_id not in known]
        if fresh:
            pending = self.data["pending"]
            if pending is None or len(fresh) != 1:
                raise RuntimeError("发现无法对应本任务通票操作的新轮次，已停止以免重复扣票")
            draft_id, receipt = fresh[0]
            entry = {**pending, "draft_id": draft_id, "receipt": receipt,
                     "confirmed_at": self._now(), "tickets_after": None}
            self.data["entries"].append(entry)
            self.data["pending"] = None
            self._save()
        return snapshot

    def reserve(self, tickets_before: int, button_text: str):
        snapshot = self.reconcile()
        if not snapshot["has_log"]:
            raise RuntimeError("没有可核对的 Arena.log，已禁止使用通票")
        if (type(tickets_before) is not int or tickets_before < 1
                or not isinstance(button_text, str)
                or not (re.fullmatch(r"\s*使用\s*通票\s*", button_text)
                        or re.fullmatch(r"\s*1\s*通票\s*", button_text))):
            raise ValueError("没有明确的现有通票付款凭据")
        if self.data["pending"] is not None:
            raise RuntimeError("上次通票操作尚未确认，不能再次点击入场")
        if self.data["completed"] or len(self.data["entries"]) >= self.data["target"]:
            raise RuntimeError("已达到本任务通票目标，不能再次入场")
        if not snapshot["latest_mode"] or snapshot["latest_mode"]["mode"] != "NO_ACTIVE_DRAFT":
            raise RuntimeError("日志尚未确认无进行中的竞技场轮次，已禁止重复入场")
        self.data["pending"] = {"reservation_id": uuid.uuid4().hex, "reserved_at": self._now(),
                                "tickets_before": tickets_before, "button_text": button_text,
                                "payment": "existing_ticket", "payment_cost": 1}
        self._save()

    def corroborate_balance(self, tickets_after: int):
        """Use an early post-entry balance if visible; rewards may later return tickets."""
        snapshot = self.reconcile()
        if not self.data["entries"] or self.data["pending"] is not None:
            return
        entry = self.data["entries"][-1]
        if entry["tickets_after"] is not None:
            return
        mode = snapshot["latest_mode"]
        if mode and _after(mode, entry["receipt"]) and mode["mode"] in ("IN_REWARDS", "NO_ACTIVE_DRAFT"):
            return
        if type(tickets_after) is not int or tickets_after != entry["tickets_before"] - 1:
            raise RuntimeError("入场后可见通票数量与扣除一张的预期不符，已停止等待核对")
        entry["tickets_after"] = tickets_after
        self._save()

    def complete_at_entry(self):
        snapshot = self.reconcile()
        if self.data["completed"]:
            return True
        if self.data["pending"] is not None or len(self.data["entries"]) != self.data["target"]:
            return False
        mode, last = snapshot["latest_mode"], self.data["entries"][-1]
        if not mode or mode["mode"] != "NO_ACTIVE_DRAFT" or not _after(mode, last["receipt"]):
            raise RuntimeError("通票目标已达到，尚未核实最后一轮领奖结束；不会继续入场")
        self.data["completed"] = True
        self.data["completed_at"] = self._now()
        self._save()
        return True
