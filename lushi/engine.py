from __future__ import annotations

from dataclasses import asdict, dataclass
from copy import copy, deepcopy
from datetime import datetime
import json
import re
import threading
import time
import traceback
from difflib import SequenceMatcher
from types import SimpleNamespace

from .backend import deck_install, open_mumu
from .config import CONSTRUCTED_MODES, RANKED_FORMATS, Config, DATA, decks, decks_for_mode, in_schedule, mac_log_setup_issue
from .driver import FOREGROUND_PAUSE, WindowsDriver, Layout, InputPaused, EmergencyStop, neutral_pointer
from .logs import LogFollower, client_data_version, queued_deck_code
from .strategy_library import PATCH, POLICY_REVISION, current_card_rules, ladder_applies, ladder_cards_apply, snapshot_applies
from .vision import Vision, normalized


class CardNotRecognized(RuntimeError):
    """The hovered hand card could not be independently identified."""


class AssemblePanelNotRecognized(RuntimeError):
    """Only a visible Assemble panel mismatch, never an input/stop failure."""


class TimelinePanelNotVisible(RuntimeError):
    """The log offered Rewind before both buttons could be read."""


_TIMELINE_BUTTONS = {"TIME_000ta": "维持", "TIME_000tb": "回溯"}
_MAC_NOTICE_LABELS = {"card_update": "卡牌变动通知", "card_ban": "卡牌禁用提示", "weekly_notice": "每周任务通知"}
_MAC_ENTRY_LABELS = {"landing": "点击开始", "hub": "传统对战", **_MAC_NOTICE_LABELS}

_PLAY_ALTERNATIVE_PROFILES = {
    "VAC_917t": ("SPELL", 1, "使一个随从获得+1/+2。", None, set()),
    "BE_152t": ("SPELL", 2, "使一个随从获得+2/+3。", None, set()),
    "WW_816t": ("MINION", 1, "嘲讽", (1, 2), {"TAUNT"}),
    "JAIL_328": ("MINION", 2, "亡语：如果你的牌库中没有中立卡牌，随机获取一张圣骑士牌，其法力值消耗减少（2）点。",
                 (2, 2), {"DEATHRATTLE"}),
}
_SCARLET_DRAW_TAGS = {"1043", "1380", "1570"}
_SCARLET_COPY_TAGS = {"RARITY", "DEATHRATTLE", "POWERED_UP", "1068", "3669", "4741",
                      "COPIED_FROM_ENTITY_ID", "CRAFTABLE_OUTPUT_POWER"} | _SCARLET_DRAW_TAGS


@dataclass
class MuMuReconnect:
    started: float
    attempts: int = 0
    retry_at: float = 0.0


class Engine:
    def __init__(self, config: Config, emit=None):
        self.config = config
        self.emit_callback = emit or (lambda event: None)
        self.stop_event = threading.Event()
        self.started = time.monotonic()
        self.stats = dict(phase="待机", message="", games=0, wins=0, losses=0, turn=0, hand=[], actions=0, elapsed=0)
        self.driver = None
        self.log_install_dir = deck_install(config)
        self.follower = LogFollower(self.log_install_dir)
        self.mumu_logs = None
        self.mumu_reconnect = None
        self.observed_options = set()
        self.completed = set()
        self.pending = None
        self.last_progress = time.monotonic()
        self.game_started = None
        self.selected_deck = False
        self.queued_deck = None
        self.strategy_game = None
        self.strategy_identity = None
        self.strategy_record = {}
        self.awaiting_match = False
        self.active_game_key = None
        self.navigation_tries = 0
        self.last_scene = ""
        self.mulligan_done = set()
        self.choice_attempts = {}
        self.timeline_wait = None
        self.assemble_submitted = set()
        self.battlecry_placement = None
        self.play_receipt_plan = None
        self.play_alternative_plan = None
        self.last_ocr = ""
        self.session_file = None
        self.joined_in_progress = False
        self.match_errors = 0
        self.retry_after = 0
        self.license_manager = None
        self.arena = None
        self.blocked_sources = set()
        self.auto_focus_attempts = 0
        self.next_auto_focus_at = 0.0

    def emit(self, event, **data):
        payload = {"event": event, "time": datetime.now().isoformat(timespec="seconds"), **data}
        if self.session_file:
            with self.session_file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False, default=str)+"\n")
        self.emit_callback(payload)

    def status(self, phase, message=""):
        if self.stats["phase"] != phase or (message and self.stats["message"] != message):
            self.stats.update(phase=phase, message=message)
            self.emit("status", phase=phase, message=message)

    def snapshot(self):
        result = {**self.stats, "elapsed": round(time.monotonic()-self.started)}
        if self.arena and getattr(self.arena, "goal_active", False):
            result["arena_tickets"] = self.arena.ticket_progress()
        return result

    @property
    def ticket_goal_active(self):
        return self.config.mode == "arena" and self.config.arena_ticket_goal > 0

    def time_limit_reached(self):
        return not self.ticket_goal_active and time.monotonic()-self.started > self.config.max_minutes*60

    def stop(self): self.stop_event.set()

    def focus_pause_message(self, *, observe=False):
        if self.config.backend == "mumu":
            if self.config.auto_focus and not observe:
                return "炉石已离开模拟器前台，触控已暂停，将尝试重新打开炉石。按 F8 停止。"
            return "请在所选 MuMu 实例内打开炉石。返回游戏后继续，按 F8 停止。"
        if self.config.auto_focus and not observe:
            return "炉石不在前台，已暂停输入；会自动恢复前台，按 F8 停止。"
        return FOREGROUND_PAUSE

    def handle_foreground_loss(self, *, observe=False):
        """Optionally restore the game window, without clicking any controls."""
        self.driver.stopped()
        now = time.monotonic()
        self.last_progress = now
        if not self.config.auto_focus or observe:
            self.status("暂停输入", self.focus_pause_message(observe=observe))
            return
        if now < self.next_auto_focus_at:
            self.status("暂停输入", self.focus_pause_message())
            return
        self.auto_focus_attempts += 1
        self.next_auto_focus_at = now + 3.0
        self.status("暂停输入", f"炉石不在前台，正在自动恢复前台（{self.auto_focus_attempts}/3）；按 F8 停止。")
        # activate itself enforces authorization, stop and window-validity
        # checks. Do not catch or retry those failures as focus problems.
        self.driver.activate()
        self.driver.stopped()
        if self.driver.foreground():
            self.auto_focus_attempts = 0
            self.status("准备继续", "已恢复炉石前台，下一轮检查后继续；按 F8 停止。")
        elif self.auto_focus_attempts >= 3:
            raise EmergencyStop("连续 3 次无法恢复炉石前台，已停止自动运行")

    def pause(self, seconds):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            if self.driver: self.driver.stopped()
            if self.stop_event.wait(min(.1, max(0, deadline-time.monotonic()))):
                raise EmergencyStop("停止指令")

    def run(self, observe=False, *, click_test=False):
        from .cards import Cards
        from .policy import Policy
        self.started = time.monotonic()
        DATA.mkdir(parents=True, exist_ok=True)
        self.session_file = DATA / ("session-"+datetime.now().strftime("%Y%m%d-%H%M%S")+".jsonl")
        try:
            self.config.validate()
            if click_test and (observe or self.config.backend != "macos"):
                raise RuntimeError("点击测试仅适用于 macOS 客户端，不能在只读观察中执行")
            if not observe:
                from .licensing import LicenseManager
                self.license_manager = LicenseManager()
                self.license_manager.refresh_if_needed()
                self.license_manager.require_valid()
            if self.config.backend == "mumu":
                from .mumu import MuMuDriver
                from .mumu_logs import MuMuLogFollower, MuMuLogs
                self.status("连接模拟器", f"正在连接 MuMu 实例 {self.config.mumu_index}")
                device = open_mumu(self.config)
                self.driver = MuMuDriver(self.stop_event, device, read_only=observe)
                self.mumu_logs = MuMuLogs(device)
                self.log_install_dir = str(self.mumu_logs.install_dir)
                self.follower = MuMuLogFollower(self.mumu_logs)
                if not observe:
                    self.mumu_logs.require_enabled(self.config.mode)
                self.emit("log", message=f"已连接 MuMu 实例 {device.instance.index} · {device.instance.name}",
                          backend="mumu", instance=device.instance.index)
            elif self.config.backend == "macos":
                from .mac_driver import MacDriver
                if not observe and (issue := mac_log_setup_issue(self.log_install_dir, self.config.mode)):
                    raise RuntimeError(issue)
                self.driver = MacDriver(self.stop_event, self.config.install_dir, read_only=observe)
            else:
                self.driver = WindowsDriver(self.stop_event, self.config.install_dir, read_only=observe)
            if self.license_manager:
                self.driver.authorization_check = self.license_manager.require_valid
            if click_test:
                self.vision = Vision()
                self._test_mac_click()
                return
            self.layout = Layout(self.config, self.driver)
            self.status("初始化", "加载本地认牌与决策引擎")
            self.cards = Cards()
            if not len(self.cards):
                self.status("下载认牌库", "首次运行正在获取公开的中文卡牌资料")
                self.cards = Cards.download()
            self.policy = Policy(self.cards, strategy="balanced" if self.config.mode == "arena" else self.config.strategy)
            self.vision = Vision()
            if self.config.mode == "arena" and not observe:
                from .arena import ArenaController
                if self.mumu_logs:
                    self.mumu_logs.sync()
                    if self.config.arena_ticket_goal:
                        self.mumu_logs.require_current_arena_task(self.config.arena_task_id)
                self.arena = ArenaController(self)
                if self.arena.goal_active and self.arena.ticket_progress()["completed"]:
                    self.status("已完成", "该通票任务已完成全部轮次，不会再次启动或使用通票")
                    return
            self.follower.poll()
            existing = self.follower.parser.state
            self.joined_in_progress = existing.created and not existing.complete
            if existing.complete:
                self.completed.add(self.completion_key(existing))
            if not observe:
                prepare = ("3 秒后切入炉石；会自动恢复前台，F8 停止" if self.config.auto_focus
                           else "3 秒后切入炉石；F8 停止，切出游戏自动暂停输入")
                if self.config.backend == "mumu":
                    prepare = f"3 秒后在 MuMu 实例 {self.config.mumu_index} 内操作炉石。按 F8 停止。"
                self.status("准备运行", prepare)
                self.pause(3)
                self.driver.activate()
                if self.config.auto_focus:
                    self.next_auto_focus_at = time.monotonic() + 3.0
                    self.auto_focus_attempts = int(not self.driver.foreground())
                try:
                    if not self.driver.foreground():
                        self.status("暂停输入", self.focus_pause_message())
                    elif self.joined_in_progress and not existing.local_choice():
                        neutral_pointer(self.driver, cancel=True)
                except InputPaused as error:
                    message = self.focus_pause_message() if not self.driver.foreground() else str(error)
                    self.status("暂停输入", message)
            while not self.stop_event.is_set():
                self.driver.stopped()
                if self.license_manager:
                    self.license_manager.refresh_if_needed()
                    self.license_manager.require_valid()
                if self.time_limit_reached():
                    self.status("已停止", "达到运行时间上限")
                    break
                if self.config.schedule_enabled and not in_schedule(self.config.schedule_start, self.config.schedule_end):
                    self.status("已停止", "已到托管时段结束时间")
                    break
                self.follower.poll()
                state = self.follower.parser.state
                self.cards.enrich(state)
                if state.created and not state.complete and state.local_id and state.game_type:
                    self.sync_strategy(state)
                self.stats["turn"] = state.turn
                self.stats["hand"] = [f"{e.num('COST')}费 {e.name or e.card_id}" for e in state.group(state.local_id, "HAND") if e.card_id]
                self.emit_callback({"event": "snapshot", **self.snapshot()})
                if not self.driver.foreground():
                    self.handle_foreground_loss(observe=observe)
                    self.pause(.4)
                    continue
                self.auto_focus_attempts = 0
                try:
                    if observe:
                        self.observe(state)
                    elif state.created and not state.complete:
                        self.game_tick(state)
                    else:
                        self.menu_tick(state)
                except InputPaused as error:
                    message = self.focus_pause_message(observe=observe) if not self.driver.foreground() else str(error)
                    self.status("暂停输入", message)
                    self.pending = None
                if self.stop_event.is_set(): break
                self.pause(.35)
        except EmergencyStop as error:
            self.status("已停止", str(error))
        except Exception as error:
            self.status("需要处理", str(error))
            self.emit("error", message=str(error), detail=traceback.format_exc())
            if hasattr(self, "last_frame"):
                try:
                    evidence = DATA / (self.session_file.stem + "-error.png")
                    self.last_frame.save(evidence)
                    self.emit("log", message="已保留错误发生时的画面", screenshot=evidence.name,
                              labels=self.last_ocr)
                except OSError:
                    pass
        finally:
            try:
                self.emit("finished", **self.snapshot())
                if self.arena and hasattr(self.arena, "close"):
                    self.arena.close()
            finally:
                if self.driver and hasattr(self.driver, "close"):
                    self.driver.close()

    def sync_strategy(self, state):
        game = self.follower.generation, state.game_number
        if self.strategy_game != game:
            self.strategy_game = game
            self.strategy_identity = None
            self.strategy_record = {}
            self.game_deck_code = (self.queued_deck[1] if self.queued_deck
                                   and self.queued_deck[0] == self.follower.generation else "")
            self.queued_deck = None
            path = self.follower.path
            self.game_data_version = client_data_version(path.parent if path else None)
        hero = self.policy.hero_class(state, state.local_id)
        day = datetime.now().date()
        applicable = snapshot_applies(self.game_data_version, day)
        field = ladder_applies(self.game_data_version, day)
        mechanics = ladder_cards_apply(self.game_data_version, day)
        # Decks.log can flush after Power.log has already identified the hero.
        # Re-read this game's queue record when the deck log actually changes.
        deck_log = None
        if state.game_type in ("GT_RANKED", "GT_CASUAL") and self.follower.path:
            try:
                stamp = self.follower.path.with_name("Decks.log").stat()
                deck_log = stamp.st_mtime_ns, stamp.st_size
            except OSError:
                pass
        identity = state.game_type, state.format_type, hero, applicable, field, mechanics, state.create_clock, deck_log
        if identity == self.strategy_identity:
            return
        self.strategy_identity = identity
        arena = self.arena.data if self.arena and state.game_type == "GT_ARENA" else {}
        if state.game_type in ("GT_RANKED", "GT_CASUAL") and self.follower.path:
            actual_code = queued_deck_code(self.follower.path.parent, state)
            if actual_code:
                self.game_deck_code = actual_code
        self.policy.bind_deck(state, self.game_data_version if applicable or mechanics else None, self.game_deck_code,
                              arena.get("deck", ()), arena.get("hero_class", ""), field=field, mechanics=mechanics)
        self.strategy_record = dict(policy_revision=POLICY_REVISION, data_version=self.game_data_version,
                                    strategy_snapshot=PATCH if self.policy.guide else None,
                                    hero_class=hero, strategy_profile=self.policy.profile_name,
                                    hsguru_archetype=self.policy.study.archetype if self.policy.study else None)
        message = f"本局策略 · {self.policy.profile_name}"
        match = self.policy.deck_match
        core = self.policy.core_cards
        self.strategy_record.update(strategy_core=list(core), core_only=self.policy.core_plan is not None)
        if match:
            self.strategy_record.update(reference_overlap=match.overlap if match.guide.code else None,
                                        reference_size=match.total, reference_exact=match.exact if match.guide.code else None)
        if core:
            message += " · 核心牌 " + "、".join(self.policy.cards.get(cid).get("name", cid) for cid in core)
        if self.policy.unmet_core:
            message += " · " + self.policy.unmet_core
        constructed = state.game_type in ("GT_RANKED", "GT_CASUAL") and state.format_type in RANKED_FORMATS.values()
        if constructed and mechanics and not field:
            message += " · 使用同版本卡牌效果，三日胜率已归档"
        elif constructed and not applicable:
            message += " · 客户端数据或日期超出该格式的卡表适用范围"
        elif constructed and not current_card_rules(self.policy.cards):
            message += " · 本机卡牌资料需要更新"
        self.emit("log", message=message, **self.strategy_record)

    def observe(self, state):
        self.status("仅观察", "读取战局与建议，不发送鼠标输入")
        key = (self.follower.generation, state.game_number, state.options_version)
        if state.options_valid and key not in self.observed_options:
            self.observed_options.add(key)
            action = self.policy.choose(state)
            if action: self.emit("log", message="建议："+action.reason, action=asdict(action))
        self.pause(.7)

    def read_scene(self, save=False, *, allow_reconnect=False):
        return self.recognize_scene(self.driver.capture(), save=save, allow_reconnect=allow_reconnect)

    def recognize_scene(self, im, *, save=False, allow_reconnect=False):
        self.last_frame = im
        scene = self.vision.read(im)
        self.last_ocr = scene.text
        if save: im.save(DATA / "last-screen.png")
        offline = self.config.backend == "mumu" and scene.mumu_offline_notice
        if offline and not allow_reconnect:
            if self.mumu_reconnect is None:
                self.mumu_reconnect = MuMuReconnect(time.monotonic())
            raise InputPaused("MuMu 炉石显示离线提示，已暂停当前战局动作")
        if scene.kind == "disconnected" and not offline:
            raise RuntimeError("游戏连接中断，请恢复连接后重新启动")
        if self.config.backend == "macos" and scene.find("游戏菜单", exact=True, x_min=.35, x_max=.65):
            raise InputPaused("游戏菜单已打开，关闭菜单后再继续操作")
        return scene

    def touch_preview_scene(self, point, *, delay=.45, save=False):
        # Release the finger before running OCR. The captured frame contains the
        # enlarged card, while the next drag starts from the original hand.
        with self.driver.preview(point):
            self.pause(delay)
            frame = self.driver.capture()
        return self.recognize_scene(frame, save=save)

    def completion_key(self, state):
        # Reconnecting Android can replay the same CREATE_GAME from a replaced local mirror.
        if self.config.backend == "mumu" and state.create_clock and self.follower.path:
            return self.follower.path, state.create_clock
        return self.follower.generation, state.game_number

    def wait_for_match_retry(self):
        if time.monotonic() < self.retry_after:
            self.status("等待重试", "客户端暂时无法匹配，冷却两分钟后自动重试")
            self.pause(.5)
            return True
        return False

    def handle_mumu_reconnect(self, scene, kind):
        now = time.monotonic()
        recovery = self.mumu_reconnect
        if kind != "mumu_offline" and recovery is None:
            return False
        if recovery is not None and kind != "mumu_offline":
            if scene.find("账号登录", "登录账号", "手机号登录", "密码登录", "输入验证码"):
                raise RuntimeError("重连后需要在 MuMu 中手动登录炉石")
            if scene.find("取消", exact=True, x_min=.51, x_max=.68, y_min=.69, y_max=.83):
                kind = "mumu_offline"
        if kind in ("hub", "decks", "mode_menu", "matching", "arena_entry", "arena_ready", "arena_rewards",
                    "arena_draft", "arena_heroes"):
            self.mumu_reconnect = None
            self.last_progress = now
            return False
        if recovery is None:
            recovery = self.mumu_reconnect = MuMuReconnect(now)
            self.awaiting_match = False
        if now - recovery.started >= 90:
            raise RuntimeError("MuMu 炉石重连后仍未返回游戏，请检查模拟器内的网络连接")
        if kind == "mumu_offline":
            point = scene.mumu_reconnect_control()
            if point and now >= recovery.retry_at:
                if recovery.attempts >= 3:
                    raise RuntimeError("MuMu 炉石三次重连后仍处于离线状态，请检查模拟器内的网络连接")
                self.driver.click(point)
                recovery.attempts += 1
                recovery.retry_at = now + 10
                self.status("重新连接", f"已在 MuMu 中点选重新连接（{recovery.attempts}/3），等待游戏响应")
            elif not point:
                self.status("等待重连", "检测到离线提示，正在核对重新连接按钮")
        elif kind in ("landing", "mumu_acceleration", "battle_pass_offer", "result"):
            # Allow a verified startup/result control. A bounce back to the same
            # offline panel keeps its original retry budget until a game or lobby appears.
            return False
        else:
            self.status("等待重连", "模拟器正在重新连接，等待游戏画面恢复")
        self.pause(.7)
        return True

    @staticmethod
    def _mac_entry_point(scene, *, arena=False):
        if scene.kind == "card_ban":
            return scene.card_ban_close
        if scene.kind == "card_update":
            return scene.card_update_confirm
        if scene.kind == "weekly_notice":
            return scene.weekly_notice_dismiss
        if scene.kind not in ("landing", "hub"):
            return None
        landing = scene.kind == "landing"
        labels = ("点击开始",) if landing else ("竞技模式", "竞技场") if arena else ("传统对战",)
        left, right, top, bottom = (.36, .64, .67, .90) if landing else (.35, .65, .23, .70 if arena else .60)
        buttons = [(b.x, b.y) for b in scene.boxes if b.score >= .85 and normalized(b.text) in labels
                   and left <= b.x <= right and top <= b.y <= bottom]
        if len(buttons) != 1 or (landing and not scene.find("抵制不良游戏", "注意自我保护")):
            return None
        return buttons[0]

    def _check_no_active_game(self):
        self.follower.poll()
        state = self.follower.parser.state
        if state.created and not state.complete:
            raise RuntimeError("检测到未结束的对局，已取消点击测试")

    def _test_mac_click(self):
        """One verified navigation click. Never enter the play or draft loop."""
        self._check_no_active_game()
        self.status("测试点击", "仅测试启动通知或大厅入口，不匹配、不使用通票。F8 停止。")
        self.pause(1)
        self.driver.activate()
        for _ in range(10):
            if self.driver.foreground():
                break
            self.pause(.1)
        scene = self.read_scene()
        point = self._mac_entry_point(scene, arena=True)
        if not point:
            raise RuntimeError("未确认安全的启动页、通知或主菜单按钮，本次未点击")
        label = "竞技模式" if scene.kind == "hub" else _MAC_ENTRY_LABELS[scene.kind]
        self.status("测试点击", f"已识别「{label}」，正在验证页面跳转")
        self._check_no_active_game()
        self.driver.click(point)
        self.stats["actions"] += 1
        expected = ({"arena_entry", "arena_ready", "arena_heroes", "arena_draft", "arena_rewards"}
                    if scene.kind == "hub" else {"hub", *_MAC_NOTICE_LABELS} - {scene.kind})
        for _ in range(8):
            self.pause(.65)
            after = self.read_scene()
            if after.kind in expected:
                self.status("已完成", f"点击测试通过。游戏已响应「{label}」，未匹配、未使用通票。")
                return
        raise RuntimeError(f"已点击一次「{label}」，未确认页面跳转。已停止，不会重复点击。")

    def _mac_menu_entry(self, scene):
        """Click only the identified entry control, once per fresh frame."""
        if not self.ticket_goal_active and self.stats["games"] >= self.config.max_games:
            self.status("已完成", "对局已结束，已返回炉石菜单")
            self.stop_event.set()
            return
        label = _MAC_ENTRY_LABELS[scene.kind]
        point = self._mac_entry_point(scene)
        if not point:
            if time.monotonic() - self.last_progress > 180:
                raise RuntimeError(f"未能确认「{label}」按钮，请检查炉石画面")
            self.status("等待炉石界面", f"正在等待可确认的「{label}」按钮")
            self.pause(.7)
            return
        if self.navigation_tries >= 3:
            raise RuntimeError(f"尝试点击「{label}」3 次后仍未确认页面跳转，已停止输入")
        self.status("进入对战" if scene.kind == "hub" else "进入炉石", f"点击「{label}」（第 {self.navigation_tries + 1} 次）")
        self.driver.click(point)
        self.navigation_tries += 1
        self.pause(2)

    def menu_tick(self, state):
        mumu = self.config.backend == "mumu"
        if not mumu and self.wait_for_match_retry():
            return
        key = (self.follower.generation, state.game_number)
        if state.complete and (completed_key := self.completion_key(state)) not in self.completed:
            self.completed.add(completed_key)
            result = state.result
            self.stats["games"] += 1
            self.stats["wins"] += int(result == "WON")
            self.stats["losses"] += int(result in ("LOST", "CONCEDED"))
            record = {"time": datetime.now().isoformat(), "mode": self.config.mode, "format": state.format_type,
                      "deck": self.config.deck_name, "result": result or "UNKNOWN", "turns": state.turn,
                      "duration": round(time.monotonic()-(self.game_started or self.started)),
                      "joined_in_progress": self.joined_in_progress,
                      "session": self.session_file.name}
            if self.config.backend == "mumu":
                record.update(backend="mumu", mumu_index=self.config.mumu_index)
            if self.strategy_game == key:
                record.update(self.strategy_record)
                opponent = getattr(self.policy, "opponent_guide", None)
                record["opponent_profile"] = opponent.name if opponent else ""
            if self.config.mode == "arena":
                arena_data = self.arena.data if self.arena else {}
                record.update(deck="竞技场自动选牌", hero_class=record.get("hero_class") or arena_data.get("hero_class", ""),
                              arena_deck=list(arena_data.get("deck", [])))
            with (DATA / "history.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False)+"\n")
            self.emit("stats", **record, **self.snapshot())
            self.status("结算", f"对局结果：{result}；等待返回套牌页")
            self.pending = None
            self.last_progress = time.monotonic()
            self.pause(5)
        scene = self.read_scene(save=state.complete, allow_reconnect=True) if mumu else self.read_scene(save=state.complete)
        kind = "mumu_offline" if mumu and scene.mumu_offline_notice else scene.kind
        if (self.config.backend == "macos" and kind == "decks"
                and scene.find("练习模式", exact=True, y_max=.2)):
            raise RuntimeError("当前处于练习模式，请先返回主菜单再启动对战")
        mac_constructed = self.config.backend == "macos" and self.config.mode in CONSTRUCTED_MODES
        # A blank animation frame does not prove the previous click worked.
        if mac_constructed and kind == "unknown" and self.last_scene in _MAC_ENTRY_LABELS:
            if time.monotonic() - self.last_progress > 180:
                raise RuntimeError("未能确认炉石已切换页面，请检查游戏画面")
            self.status("等待炉石界面", "正在确认页面是否已切换")
            self.pause(.6)
            return
        if kind != self.last_scene:
            self.navigation_tries = 0
            self.last_scene = kind
            self.last_progress = time.monotonic()
            self.emit("log", message="识别界面："+kind)
        if mumu:
            if self.handle_mumu_reconnect(scene, kind):
                return
            if (self.ticket_goal_active or self.stats["games"] < self.config.max_games) and self.wait_for_match_retry():
                return
            dismiss = scene.mumu_startup_control()
            if dismiss:
                label, point = dismiss
                if self.navigation_tries >= 3:
                    raise RuntimeError(f"MuMu 启动页仍显示「{label}」，请检查模拟器画面")
                self.navigation_tries += 1
                self.status("进入炉石", label)
                self.driver.click(point)
                self.pause(2.5)
                return
            if scene.kind in ("mumu_acceleration", "battle_pass_offer", "landing"):
                self.status("等待炉石界面", "正在等待 MuMu 显示可确认的启动按钮或游戏主菜单")
                self.pause(.7)
                return
        if scene.kind == "match_error":
            self.match_errors += 1
            if self.match_errors > 2:
                raise RuntimeError("客户端连续匹配失败，请恢复游戏连接后再运行")
            self.driver.click(scene.find("确定", "确认"))
            self.awaiting_match = False
            self.retry_after = time.monotonic()+120
            self.last_progress = self.retry_after
            self.status("等待重试", "客户端提示稍后重试，等待两分钟")
            return
        if self.config.backend == "macos" and (kind in ("card_update", "card_ban")
                                                or mac_constructed and kind in _MAC_ENTRY_LABELS):
            self._mac_menu_entry(scene)
            return
        if self.arena and self.arena.tick(scene, state):
            return
        if scene.kind == "decks":
            if self.stats["games"] >= self.config.max_games:
                self.status("已完成", f"已完成 {self.stats['games']} 局并返回套牌页")
                self.stop_event.set()
                return
            desired = CONSTRUCTED_MODES.get(self.config.mode)
            if not desired:
                return
            if not scene.find(desired, y_max=.12):
                self.status("选择模式", "切换到"+desired+"对战")
                self.driver.click(self.layout.anchor("mode_menu"))
                self.pause(1.5)
                return
            selected = scene.find(self.config.deck_name, x_min=.61, y_min=.5, y_max=.75, exact=True)
            if not selected:
                card = scene.find(self.config.deck_name, x_max=.58, y_min=.16, y_max=.85, exact=True)
                if card:
                    self.status("选择卡组", self.config.deck_name)
                    self.driver.click(card)
                    self.pause(1.2)
                    return
                self.navigation_tries += 1
                if self.navigation_tries > 5:
                    raise RuntimeError(f"在套牌页未找到“{self.config.deck_name}”，请检查卡组名字或套牌页")
                self.driver.click(self.layout.anchor("next_decks"))
                self.pause(1.5)
                return
            button = scene.find("开始", y_min=.65, x_min=.6)
            if button:
                try:
                    named = [d for d in decks(self.log_install_dir) if d["name"] == self.config.deck_name]
                    matching = decks_for_mode(named, self.config.mode)
                    if named and not matching:
                        raise RuntimeError(f"“{self.config.deck_name}”不属于{desired}套牌，请检查所选模式")
                    if len(matching) > 1:
                        raise RuntimeError(f"{desired}模式有多套同名牌组“{self.config.deck_name}”，无法确认所选套牌")
                    code = matching[0]["code"] if matching else ""
                except OSError:
                    code = ""
                self.status("匹配中", f"{desired} · {self.config.deck_name}")
                self.driver.click(button)
                self.queued_deck = (self.follower.generation, code)
                self.selected_deck = True
                self.awaiting_match = True
                self.last_progress = time.monotonic()
                self.pause(3)
                return
        elif scene.kind == "mode_menu":
            word = CONSTRUCTED_MODES.get(self.config.mode)
            if not word:
                return
            button = scene.find(word, y_max=.75)
            if button:
                # The caption is a tooltip ribbon; the shield above it is the actual button.
                self.driver.click((button[0], max(.2, button[1]-.22)))
                self.pause(1.5)
                return
        elif scene.kind == "hub":
            if self.stats["games"] >= self.config.max_games:
                self.status("已完成", "对局已结束，返回主菜单")
                self.stop_event.set()
                return
            self.status("进入对战", "打开传统对战")
            self.driver.click(scene.find("传统对战"))
            self.pause(2)
            return
        elif scene.kind == "matching":
            self.awaiting_match = True
            self.status("匹配中", "等待对手")
        elif state.complete and not self.awaiting_match:
            if time.monotonic()-self.last_progress > 90:
                raise RuntimeError("结算页面未能返回，请手动关闭当前弹层后继续")
            if mumu:
                point = scene.mumu_result_control(state.result)
                if not point:
                    self.status("等待结算", "对局结果已记录，等待 MuMu 显示可确认的结算控件或主菜单")
                    self.pause(.7)
                    return
            else:
                point = scene.find("点击继续", "点击任意位置") or (.5, .82)
            self.status("结算", "关闭结算画面")
            self.driver.click(point)
            self.pause(2)
            return
        if time.monotonic()-self.last_progress > 180:
            raise RuntimeError("180 秒未进入对局："+scene.text[:180])
        self.pause(.6)

    def game_tick(self, state):
        game_key = (self.follower.generation, state.game_number)
        if self.active_game_key != game_key:
            if self.active_game_key is not None:
                self.joined_in_progress = False
            self.active_game_key = game_key
            self.awaiting_match = False
            self.pending = None
            self.game_started = time.monotonic()
            self.battlecry_placement = None
            self.last_progress = self.game_started
            self.emit("log", message=f"战局已建立：{state.game_type} / {state.format_type}")
        if state.game_type:
            if self.config.mode in RANKED_FORMATS and state.game_type == "GT_RANKED" and not state.format_type:
                self.status("载入战局", "等待客户端确认天梯格式")
                return
            allowed = ((self.config.mode == "casual" and state.game_type == "GT_CASUAL")
                       or (self.config.mode in RANKED_FORMATS and state.game_type == "GT_RANKED"
                           and state.format_type == RANKED_FORMATS[self.config.mode])
                       or (self.config.mode == "arena" and state.game_type == "GT_ARENA"))
            if not allowed:
                raise RuntimeError(f"当前对局 {state.game_type}/{state.format_type} 与所选模式不符，已停止操作")
        else:
            self.status("载入战局", "等待模式确认")
            return
        if not state.local_id:
            self.status("载入战局", "等待本方身份")
            return
        if self.mumu_reconnect is not None:
            # A known dialog can expose End Turn or a pending choice beneath it.
            # Re-read before replaying that input, only during an offline episode.
            scene = self.read_scene(allow_reconnect=True)
            cancel = scene.find("取消", exact=True, x_min=.51, x_max=.68, y_min=.69, y_max=.83)
            if scene.mumu_offline_notice or cancel:
                self.handle_mumu_reconnect(scene, "mumu_offline")
            elif (scene.kind == "mulligan" or
                  scene.find("结束回合", "对手回合", exact=True, x_min=.68, y_min=.30, y_max=.60)):
                self.mumu_reconnect = None
                self.last_progress = time.monotonic()
            else:
                self.handle_mumu_reconnect(scene, "unknown")
            return  # The next poll revalidates the current turn and legal actions.
        self.verify_sent(state)
        choice = state.local_choice()
        if choice:
            if self.pending: self.check_pending(state)
            if choice.kind == "MULLIGAN":
                self.do_mulligan(state, choice)
            else:
                self.do_choice(state, choice)
            return
        if self.pending:
            if not self.check_pending(state): return
        if not state.my_turn:
            self.status("对手回合", f"第 {state.turn} 回合，等待对手")
            self.last_progress = time.monotonic()
            return
        if not state.options_valid or time.monotonic()-state.options_at < .45:
            self.status("等待动画", "等待合法动作列表刷新")
            if time.monotonic()-self.last_progress > 65:
                raise RuntimeError("己方回合长时间没有可用日志动作，已停止；请检查日志或特殊弹窗")
            return
        context = self.action_context(state)
        scene = self.read_scene()
        if not self.revalidate_action_context(state, context, phase="回合画面识别"):
            return
        if not scene.find("结束回合", x_min=.7, y_min=.3, y_max=.6):
            self.status("等待动画", "日志已就绪，等待画面进入可操作回合")
            return
        turn_key = (self.follower.generation, state.game_number, state.turn)
        self.blocked_sources = {key for key in self.blocked_sources if key[:3] == turn_key}
        blocked = {key[3] for key in self.blocked_sources}
        decision_state = state
        if blocked:
            decision_state = copy(state)
            decision_state.options = [option for option in state.options if option.entity_id not in blocked]
        action = self.policy.choose(decision_state)
        if action is None:
            self.status("等待动作", "策略未生成可执行动作")
            if time.monotonic()-self.last_progress > 30:
                raise RuntimeError("无法为当前特殊状态生成动作，已停止")
            return
        if not self.revalidate_action_context(state, context, phase="策略计算"):
            return
        self.status("己方回合", action.reason)
        sent_version = state.sent_action_version
        if self.execute(state, action) is False:
            return
        self.stats["actions"] += 1
        self.emit("log", message=action.reason, action=asdict(action), turn=state.turn,
                  source_name=state.entity(action.source).name if action.source else "",
                  target_name=state.entity(action.target).name if action.target else "",
                  options_version=state.options_version,
                  **({"coin_equivalence": self.play_receipt_plan} if self.play_receipt_plan else {}),
                  **({"action_alternatives": self.play_alternative_plan} if self.play_alternative_plan else {}))
        self.pending = dict(action=action, version=state.options_version, at=time.monotonic(), retries=0,
                            game=state.game_number, generation=self.follower.generation, turn=state.turn,
                            sent_version=sent_version, confirmed=False)
        if self.play_receipt_plan:
            self.pending["coin_equivalence"] = self.play_receipt_plan
        if self.play_alternative_plan:
            self.pending["action_alternatives"] = self.play_alternative_plan
        self.pause(self.config.action_delay)

    def check_pending(self, state):
        self.verify_sent(state)
        p = self.pending
        if (p.get("generation") != self.follower.generation or p.get("game") != state.game_number
                or state.options_version != p["version"] or state.turn != p["turn"] or state.complete or state.local_choice()):
            if not p.get("confirmed"):
                self.emit("log", message="局面已更新，上一步未获发送回执，重新规划", outcome="not-confirmed")
            self.pending = None
            self.battlecry_placement = None
            self.last_progress = time.monotonic()
            return True
        elapsed = time.monotonic()-p["at"]
        if p.get("confirmed"):
            self.status("等待反馈", "动作已确认，等待新的合法动作")
            if elapsed > 30:
                raise RuntimeError("已确认动作后日志长期没有更新，已停止输入")
            return False
        if elapsed < 7:
            self.status("等待反馈", "等待游戏确认上一步动作")
            return False
        if p["retries"] >= 1 and (state.options_valid or elapsed > 30):
            context = self.action_context(state, p["action"])
            self.read_scene(save=True)
            if not self.revalidate_action_context(state, context, p["action"], phase="重试超时画面识别",
                                                 require_actionable=False):
                self.pending = None
                return True
            raise RuntimeError("动作重试后仍未收到游戏确认："+p["action"].reason)
        if state.options_valid and state.my_turn:
            self.emit("log", message="未收到动作确认，重新识别后重试一次")
            if self.battlecry_placement is not None:
                # The client has only previewed the minion. Retry its target,
                # never cancel it then reuse an inserted queue or play it twice.
                self.finish_battlecry_target(state, p["action"])
                p.update(retries=1, at=time.monotonic())
                return False
            context = self.action_context(state, p["action"])
            self.read_scene(save=True)
            if not self.revalidate_action_context(state, context, p["action"], phase="动作重试画面识别"):
                self.pending = None
                return True
            neutral_pointer(self.driver, cancel=True)
            self.battlecry_placement = None
            self.pause(.3)
            if self.execute(state, p["action"]) is False:
                if not p.get("confirmed"):
                    self.emit("log", message="重试前未能核对源手牌，撤销等待并重新规划", outcome="not-confirmed")
                self.pending = None
                return True
            p.update(retries=1, at=time.monotonic())
        elif elapsed > 30:
            raise RuntimeError("动作执行后日志长期没有反馈，已停止输入")
        return False

    def verify_sent(self, state):
        p = self.pending
        if (not p or p.get("generation") != self.follower.generation or p.get("game") != state.game_number
                or p.get("confirmed") or state.sent_action_version <= p.get("sent_version", state.sent_action_version)):
            return
        sent, action = state.last_sent_action, p["action"]
        expected_source = action.source if action.kind != "end_turn" else 0
        expected_kind = "END_TURN" if action.kind == "end_turn" else "POWER"
        expected_index = getattr(action, "option_index", -1)
        plan = p.get("coin_equivalence")
        alternatives = p.get("action_alternatives")
        source_matches = (self.allowed_alternative_receipt(p, sent) if alternatives else
                          self.equivalent_coin_receipt(p, sent) if plan else
                          sent.get("source") == expected_source and (expected_index < 0 or sent.get("index") == expected_index))
        if (not sent.get("matched") or not source_matches or sent.get("target", 0) != action.target
                or sent.get("kind") != expected_kind or sent.get("sub_index", -1) != getattr(action, "sub_index", -1)):
            actual = state.entity(sent.get("source", 0)).name
            raise RuntimeError(f"游戏执行与预期不符：计划 {state.entity(expected_source).name or action.kind}"
                               f"（实体{expected_source}，选项{expected_index}），实际 {actual or sent.get('kind')}"
                               f"（实体{sent.get('source')}，选项{sent.get('index')}）；已停止，请检查手牌定位")
        p["confirmed"] = True
        p["actual_source"] = sent.get("source")
        self.battlecry_placement = None
        equivalent_copy = bool(plan and sent.get("source") != expected_source)
        alternative_copy = bool(alternatives and sent.get("source") != expected_source)
        self.emit("log", message=("游戏已确认事先允许的备选动作" if alternative_copy else
                                 "游戏已确认等价幸运币副本" if equivalent_copy else "游戏已确认动作"),
                  source=sent.get("source"), target=sent.get("target"), options_id=sent.get("options_id"),
                  **({"planned_source": expected_source, "option_index": sent.get("index"),
                      "outcome": "equivalent-copy" if equivalent_copy else "planned-copy"} if plan else {}),
                  **({"planned_source": expected_source, "option_index": sent.get("index"),
                      "sub_index": sent.get("sub_index"), "card_id": sent.get("card_id"),
                      "outcome": "predeclared-alternative" if alternative_copy else "planned-copy"}
                     if alternatives else {}))

    def source_to_destination(self, start, destination, delay):
        if self.config.backend == "mumu":
            self.driver.drag(start, destination)
        else:
            self.driver.click(start)
            self.pause(delay)
            self.driver.click(destination)

    def execute(self, state, action):
        self.play_receipt_plan = None
        self.play_alternative_plan = None
        kind = action.kind
        if kind == "end_turn":
            if self.config.backend == "macos":
                # The button moves horizontally with the Mac window's aspect ratio.
                # Re-read also on retry, after clearing any targeting overlay.
                context = self.action_context(state, action)
                scene = self.read_scene()
                if not self.revalidate_action_context(state, context, action, phase="结束回合按钮识别"):
                    return False
                controls = [b for b in scene.boxes if normalized(b.text) == "结束回合"
                            and b.score >= .55 and .70 <= b.x <= .95 and .35 <= b.y <= .55]
                if (len(controls) != 1 or controls[0].score < .85
                        or scene.find("对手回合", "游戏菜单", exact=True)):
                    raise RuntimeError("未能唯一确认 macOS 的结束回合按钮，已暂停输入")
                self.driver.click((controls[0].x, controls[0].y))
            else:
                self.driver.click(self.layout.anchor("end_turn"))
        elif kind == "attack":
            self.source_to_destination(self.layout.entity(state, action.source),
                                       self.layout.entity(state, action.target), .2)
        elif kind == "location":
            from .policy import LOCATION_TARGETED
            source = state.entity(action.source)
            targeted = LOCATION_TARGETED.get(source.card_id)
            option = next((o for o in state.options if o.index == action.option_index and o.entity_id == source.id
                           and o.kind == "POWER" and o.legal and not o.subs), None)
            if (source.zone != "PLAY" or source.controller != state.local_id or source.kind != "LOCATION"
                    or targeted is None or option is None or option.has_targets != targeted
                    or (action.target not in option.targets if targeted else bool(action.target))):
                raise RuntimeError("地标或目标已不在当前合法选项中")
            start = self.layout.entity(state, source.id)
            target = self.layout.entity(state, action.target) if targeted else None
            self.driver.click(start)
            if target:
                self.pause(.2)
                self.driver.click(target)
        elif kind == "titan":
            source = state.entity(action.source)
            expected_index = getattr(action, "option_index", -1)
            option = next((o for o in state.options if o.entity_id == action.source and o.legal
                           and (expected_index < 0 or o.index == expected_index)), None)
            ability_option = next((o for o in option.subs if o.index == action.sub_index and o.legal), None) if option else None
            if (source.zone != "PLAY" or source.kind != "MINION" or source.controller != state.local_id
                    or ability_option is None
                    or (ability_option.has_targets and action.target not in ability_option.targets)
                    or (not ability_option.has_targets and action.target)):
                raise RuntimeError("泰坦技能已不在当前合法选项中，已停止输入")
            ability = state.entity(ability_option.entity_id)
            ability_name = ability.name or self.cards.get(ability.card_id).get("name", "")
            if not ability_name:
                raise RuntimeError("未确认泰坦技能名称，已停止输入")
            self.driver.click(self.layout.entity(state, action.source))
            self.pause(.6)
            point = None
            for _ in range(3):
                scene = self.read_scene()
                point = scene.find(ability_name, exact=True, x_min=.15, x_max=.85, y_min=.2, y_max=.8)
                if point:
                    break
                self.pause(.3)
            if point is None:
                # No ability has been selected. Close the selector and allow
                # other legal actions; never infer a Titan's ability from an
                # attack target or an unverified choice-card position.
                neutral_pointer(self.driver, cancel=True)
                self.blocked_sources.add((self.follower.generation, state.game_number, state.turn, action.source))
                self.last_progress = time.monotonic()
                self.emit("log", message="未核对泰坦技能面板，本回合继续其他合法动作",
                          outcome="ability-unrecognized", source=action.source, turn=state.turn)
                return False
            self.driver.click(point)
            if action.target:
                self.pause(.45)
                self.driver.click(self.layout.entity(state, action.target))
        elif kind == "play":
            source = state.entity(action.source)
            target = state.entity(action.target) if action.target else None
            reflow = (source.kind == "MINION" and target is not None and target.controller == state.local_id
                      and target.zone == "PLAY" and target.kind in ("MINION", "LOCATION"))
            placement = None
            if reflow:
                if self.battlecry_placement is not None:
                    self.finish_battlecry_target(state, action)
                    neutral_pointer(self.driver)
                    return True
                self.validate_battlecry_action(state, action)
                placement = self.layout.minion_placement(state, source.id)
            if not self.play_action_legal(state, action):
                self.discard_stale_action(state, action, "源手牌识别前", "action-no-longer-legal")
                return False
            context = self.action_context(state, action)
            coin_plan = self.equivalent_coin_plan(state, action)
            alternative_plan = self.legal_alternative_plan(state, action) if not coin_plan else None
            try:
                # No click for this action has occurred yet. Only this source
                # lookup is recoverable; a target lookup after placement is not.
                start = (self.locate_hand(state, action.source, coin_plan) if coin_plan else
                         self.locate_hand(state, action.source, alternative_plan=alternative_plan) if alternative_plan
                         else self.locate_hand(state, action.source))
            except CardNotRecognized:
                if not self.revalidate_action_context(state, context, action, phase="源手牌识别失败"):
                    return False
                self.blocked_sources.add((self.follower.generation, state.game_number, state.turn, action.source))
                self.last_progress = time.monotonic()
                self.emit("log", message="本回合跳过未能核对的源手牌，继续其他合法动作",
                          outcome="source-unrecognized", source=action.source, turn=state.turn,
                          game=state.game_number)
                self.status("跳过未识别手牌", source.name+"：本回合先执行其他可核对动作")
                return False
            if not self.revalidate_action_context(state, context, action, phase="源手牌识别"):
                return False
            if coin_plan:
                # This authorization precedes every click, not a retrospective
                # relaxation after discovering that another copy was played.
                if self.equivalent_coin_plan(state, action) != coin_plan:
                    self.discard_stale_action(state, action, "等价幸运币核验", "coin-set-changed")
                    return False
                self.play_receipt_plan = coin_plan
                self.emit("log", message="计划使用事先核验的等价幸运币集合", **coin_plan)
            if alternative_plan:
                if self.legal_alternative_plan(state, action) != alternative_plan:
                    self.discard_stale_action(state, action, "备选动作核验", "alternative-set-changed")
                    return False
                self.play_alternative_plan = alternative_plan
                self.emit("log", message="计划使用事先核验的合法备选动作集合", **alternative_plan)
            # Targeted spells are dragged directly onto their target; battlecries target after placement.
            dest = (placement[0] if placement else self.layout.entity(state, action.target)
                    if action.target and source.kind == "SPELL" else self.layout.anchor("board_drop"))
            self.source_to_destination(start, dest, .25)
            if placement:
                self.battlecry_placement = dict(key=self.battlecry_key(state, action), position=placement[1],
                    board=placement[2], sent_version=state.sent_action_version)
            if action.target and source.kind != "SPELL":
                self.pause(.65)
                # A battlecry that selects a hand card changes the fan when its
                # source is lifted. Verify the target's actual preview as well;
                # the pre-play hand slot is not sufficient evidence.
                if placement:
                    self.finish_battlecry_target(state, action)
                else:
                    target = state.entity(action.target)
                    point = (self.locate_hand(state, action.target) if target.zone == "HAND"
                             else self.layout.entity(state, action.target))
                    self.driver.click(point)
            sub = getattr(action, "sub_index", -1)
            if sub >= 0:
                self.pause(.9)
                expected_index = getattr(action, "option_index", -1)
                opt = next((o for o in state.options if o.entity_id == action.source
                            and (expected_index < 0 or o.index == expected_index)), None)
                if opt:
                    # Most choose-one cards have two options; positions are based on actual suboption count.
                    index = next((i for i, item in enumerate(opt.subs) if item.index == sub), 0)
                    self.driver.click(self.layout.choice(index, len(opt.subs)))
        elif kind == "hero_power":
            self.driver.click(self.layout.anchor("hero_power"))
            if action.target:
                self.pause(.45)
                self.driver.click(self.layout.entity(state, action.target))
        elif kind == "choice":
            choice = state.local_choice()
            if (not choice or choice.kind != "GENERAL" or choice.done
                    or not 0 <= action.choice_index < len(choice.entities)
                    or choice.entities[action.choice_index] != action.source):
                raise RuntimeError("选择已不在当前本方选项中，已停止输入")
            if self.is_assemble_choice(state, choice):
                self.execute_assemble_choice(state, choice, action)
                neutral_pointer(self.driver)
                return True
            if any(state.entity(e).card_id in _TIMELINE_BUTTONS for e in choice.entities):
                point = self.timeline_choice_point(state, choice, action)
            else:
                point = self.layout.choice(action.choice_index, len(choice.entities))
            self.driver.click(point)
        else:
            raise RuntimeError("未知动作："+kind)
        neutral_pointer(self.driver)
        return True

    def action_context(self, state, action=None):
        """Freeze input-relevant values; the parser mutates GameState in place."""
        def option_key(option):
            return (option.index, option.kind, option.entity_id, option.error, option.has_targets,
                    tuple(option.targets), tuple(option_key(sub) for sub in option.subs))
        # Hand/board membership, fan/board order, costs and target identities
        # can change without an options-version bump. Player resources and the
        # game STEP also matter before CURRENT_PLAYER or TURN changes arrive.
        entity_keys = tuple((entity.id, entity.card_id, tuple(sorted(entity.tags.items())))
                            for entity in sorted(state.entities.values(), key=lambda entity: entity.id)
                            if entity.id == 1 or entity.id in state.players.values()
                            or entity.zone in ("HAND", "PLAY"))
        action_key = None if action is None else (action.kind, action.source, action.target,
                    getattr(action, "option_index", -1), getattr(action, "sub_index", -1))
        return (self.follower.generation, id(state), state.game_number, state.local_id,
                tuple(sorted(state.players.items())), state.game_type, state.format_type,
                state.turn, state.my_turn, state.complete, state.options_id, state.options_version,
                state.options_valid, state.options_at, state.sent_action_version,
                tuple(option_key(option) for option in state.options), entity_keys,
                tuple((choice.id, choice.player, choice.kind, choice.done, tuple(choice.entities))
                      for choice in state.choices.values()), action_key)

    def discard_stale_action(self, state, action, phase, reason):
        self.emit("log", message="识别或计算期间局面已变化，放弃旧动作并重新规划",
                  outcome="stale-action", phase=phase, reason=reason, game=state.game_number,
                  turn=state.turn, source=action.source if action else 0)
        self.status("重新规划", "局面已更新，等待当前合法动作")

    def revalidate_action_context(self, state, context, action=None, *, phase, require_actionable=True):
        self.follower.poll()
        current = self.follower.parser.state
        # A receipt arriving during OCR belongs to the pending attempt before
        # it is invalidated. Same-game mismatches must still stop execution;
        # verify_sent itself excludes another game or log generation.
        self.verify_sent(current)
        reason = None
        if current is not state:
            reason = "state-replaced"
        elif self.action_context(current, action) != context:
            reason = "context-changed"
        elif require_actionable and (not current.my_turn or current.complete or not current.options_valid or current.local_choice()
                or current.game.tags.get("STEP", "MAIN_ACTION") != "MAIN_ACTION"):
            reason = "turn-not-actionable"
        elif require_actionable and action is not None and action.kind == "play" and not self.play_action_legal(current, action):
            reason = "action-no-longer-legal"
        if reason:
            self.discard_stale_action(current, action, phase, reason)
            return False
        return True

    @staticmethod
    def play_action_legal(state, action):
        source = state.entities.get(action.source)
        if (not state.my_turn or state.complete or not state.options_valid or state.local_choice()
                or state.game.tags.get("STEP", "MAIN_ACTION") != "MAIN_ACTION"
                or source is None or source.zone != "HAND" or source.controller != state.local_id
                or source.kind not in ("MINION", "SPELL", "WEAPON", "LOCATION")):
            return False
        expected = getattr(action, "option_index", -1)
        options = [option for option in state.options if option.kind == "POWER" and option.entity_id == source.id
                   and option.error == "NONE" and (expected < 0 or option.index == expected)]
        if len(options) != 1:
            return False
        option = options[0]
        sub_index = getattr(action, "sub_index", -1)
        if option.subs:
            branches = [sub for sub in option.subs if sub.index == sub_index]
            if len(branches) != 1:
                return False
            option = branches[0]
        elif sub_index >= 0:
            return False
        return option.legal and (action.target in option.targets if option.has_targets else not action.target)

    def equivalent_coin_plan(self, state, action):
        """A narrow pre-click contract for observed identical adjacent TTN coins."""
        from .cards import plain_text
        if (action.kind != "play" or action.target or getattr(action, "sub_index", -1) != -1
                or getattr(action, "option_index", -1) < 0 or state.options_id < 0
                or not self.play_action_legal(state, action) or not getattr(self, "cards", None)):
            return None
        source = state.entities.get(action.source)
        if source.card_id != "TTN_COIN2" or source.kind != "SPELL":
            return None
        card = self.cards.get(source.card_id)
        if (card.get("type") != "SPELL" or type(card.get("cost")) is not int or card["cost"] != 0
                or re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", plain_text(card.get("text", "")).lower()) != "在本回合中获得一个法力水晶"
                or normalized(source.name) != normalized(card.get("name", ""))):
            return None
        hand = state.group(state.local_id, "HAND")
        if [entity.num("ZONE_POSITION") for entity in hand] != list(range(1, len(hand)+1)):
            return None
        same_name = [entity for entity in hand if normalized(entity.name) == normalized(source.name)]
        positions = [entity.num("ZONE_POSITION") for entity in same_name]
        if (len(same_name) < 2 or positions != list(range(positions[0], positions[0]+len(positions)))
                or positions[0] == 1 or positions[-1] == len(hand)):
            return None
        def tags(entity):
            return tuple(sorted((key, value) for key, value in entity.tags.items()
                                if key not in ("ENTITY_ID", "ZONE_POSITION")))
        base = tags(source)
        members = []
        for entity in same_name:
            if (entity.card_id != source.card_id or entity.kind != "SPELL"
                    or str(entity.tags.get("ENTITY_ID")) != str(entity.id)
                    or str(entity.tags.get("COST")) != "0" or str(entity.tags.get("COIN_CARD")) != "1"
                    or tags(entity) != base):
                return None
            options = [option for option in state.options if option.entity_id == entity.id and option.kind == "POWER"]
            if (len(options) != 1 or not options[0].legal or options[0].has_targets
                    or options[0].targets or options[0].subs):
                return None
            members.append((entity.id, options[0].index))
        ids = {entity.id for entity in same_name}
        linked_tags = ("ATTACHED", "ATTACHED_TO", "TARGET_ENTITY", "LINKED_ENTITY", "CREATOR", "DISPLAYED_CREATOR", "LAST_AFFECTED_BY")
        if any(entity.id not in ids and entity.zone not in ("GRAVEYARD", "REMOVEDFROMGAME")
               and any(entity.num(tag) in ids for tag in linked_tags) for entity in state.entities.values()):
            return None
        if (action.source, action.option_index) not in members:
            return None
        return dict(generation=self.follower.generation, game=state.game_number, options_id=state.options_id,
                    options_version=state.options_version, planned_source=action.source,
                    planned_option_index=action.option_index, card_id=source.card_id,
                    allowed=[dict(source=eid, option_index=index) for eid, index in members])

    @staticmethod
    def equivalent_coin_receipt(pending, sent):
        plan, action = pending.get("coin_equivalence"), pending["action"]
        if (not isinstance(plan, dict) or action.kind != "play" or action.target
                or getattr(action, "sub_index", -1) != -1
                or plan.get("generation") != pending.get("generation") or plan.get("game") != pending.get("game")
                or plan.get("planned_source") != action.source
                or plan.get("planned_option_index") != getattr(action, "option_index", -1)
                or plan.get("options_version") != pending.get("version")
                or sent.get("options_id") != plan.get("options_id")
                or sent.get("options_version") != plan.get("options_version")
                or plan.get("card_id") != "TTN_COIN2" or sent.get("card_id") != plan.get("card_id")
                or sent.get("target") != 0 or sent.get("sub_index") != -1 or sent.get("kind") != "POWER"):
            return False
        allowed = plan.get("allowed")
        return (isinstance(allowed, list) and len(allowed) >= 2
                and any(isinstance(item, dict) and item.get("source") == sent.get("source")
                        and item.get("option_index") == sent.get("index") for item in allowed))

    def legal_alternative_plan(self, state, action):
        """Predeclare independently acceptable actions for verified same-name copies.

        Every source has its own current Option and policy score.
        """
        from .cards import plain_text
        from .policy import Policy
        source = state.entities.get(action.source)
        if (action.kind != "play" or getattr(action, "sub_index", -1) != -1
                or not source or source.card_id not in _PLAY_ALTERNATIVE_PROFILES or state.options_id < 0
                or not self.play_action_legal(state, action) or not getattr(self, "cards", None)):
            return None
        kind, printed_cost, text, printed_stats, mechanics = _PLAY_ALTERNATIVE_PROFILES[source.card_id]
        card = self.cards.get(source.card_id)
        if (card.get("type") != kind or card.get("cost") != printed_cost
                or plain_text(card.get("text", "")) != text
                or set(card.get("mechanics", [])) != mechanics):
            return None
        scarlet = source.card_id == "JAIL_328"
        if scarlet:
            # A real Beatrix copy carries both its creator and selected sideboard
            # card. Retain those identities when comparing the candidates.
            commander = state.entities.get(source.num("CREATOR"))
            original = state.entities.get(source.num("COPIED_FROM_ENTITY_ID"))
            if (not commander or commander.card_id != "JAIL_397" or commander.controller != state.local_id
                    or source.num("DISPLAYED_CREATOR") != commander.id or source.num("CREATOR_DBID") != 126621
                    or not original or original.card_id != source.card_id or original.zone != "SETASIDE"
                    or original.controller != state.local_id):
                return None
        if kind == "SPELL":
            target = state.entities.get(action.target)
            if (not target or target.kind != "MINION" or target.zone != "PLAY"
                    or target.controller != state.local_id or target.health <= 0 or target.num("DORMANT")):
                return None
        elif action.target or (card.get("attack"), card.get("health")) != printed_stats:
            return None
        hand = state.group(state.local_id, "HAND")
        if [e.num("ZONE_POSITION") for e in hand] != list(range(1, len(hand)+1)):
            return None
        members = [e for e in hand if normalized(e.name) == normalized(source.name)]
        if len(members) < 2 or not source.name or normalized(source.name) != normalized(card.get("name", "")):
            return None
        # These fields are limited to the observed profiles. Additional
        # gameplay tags require positive verification before a copy is used.
        allowed_tags = {"CONTROLLER", "CARDTYPE", "TAG_LAST_KNOWN_COST_IN_HAND", "COST", "ZONE",
                        "ENTITY_ID", "CLASS", "ZONE_POSITION", "NUM_TURNS_IN_HAND", "CREATOR",
                        "1037", "CREATOR_DBID", "SPAWN_TIME_COUNT", "4901", "DISPLAYED_CREATOR",
                        "SPELL_SCHOOL", "PREMIUM"}
        if kind == "MINION":
            allowed_tags |= {"479", "ATK", "HEALTH", "TAUNT", "CARDRACE", "WHELP",
                             "HAS_ACTIVATE_POWER", "3085", "4472", "4997", "DAMAGE"}
        ignored = {"ENTITY_ID", "ZONE_POSITION", "NUM_TURNS_IN_HAND"}
        if scarlet:
            allowed_tags |= _SCARLET_COPY_TAGS
            ignored |= _SCARLET_DRAW_TAGS
        tags = lambda e: {k: v for k, v in e.tags.items() if k not in ignored}
        base = tags(source)
        options = []
        drawn = set()
        for entity in members:
            if (entity.card_id != source.card_id or entity.kind != kind
                    or str(entity.tags.get("ENTITY_ID")) != str(entity.id)
                    or not set(entity.tags) <= allowed_tags or tags(entity) != base
                    or any(not re.fullmatch(r"[0-9]+", str(entity.tags.get(key, "")))
                           for key in ("COST", "NUM_TURNS_IN_HAND", "CREATOR", "CREATOR_DBID", "DISPLAYED_CREATOR"))
                    or entity.num("CREATOR") <= 0):
                return None
            if kind == "MINION" and ((entity.num("ATK"), entity.num("HEALTH")) != printed_stats
                                     or entity.num("DAMAGE")
                                     or any(entity.num(mechanic) != 1 for mechanic in mechanics)):
                return None
            if scarlet:
                if entity.num("COST") != printed_cost or entity.num("TAG_LAST_KNOWN_COST_IN_HAND", -1) != printed_cost:
                    return None
                if _SCARLET_DRAW_TAGS.intersection(entity.tags):
                    # These three raw tags appeared together on ordinary draws
                    # in the 37.0.3 replay. Verify the measured hand-age relation
                    # before treating them as draw bookkeeping for this card.
                    drawn_turn = entity.num("1570")
                    if (entity.num("1043") != 1 or entity.num("1380") != 1 or not 0 < drawn_turn <= state.turn
                            or entity.num("NUM_TURNS_IN_HAND") != state.turn - drawn_turn + 1):
                        return None
                    drawn.add(str(entity.id))
            own = [o for o in state.options if o.entity_id == entity.id]
            if (len(own) != 1 or own[0].kind != "POWER" or not own[0].legal or own[0].subs
                    or (kind == "SPELL" and (not own[0].has_targets or action.target not in own[0].targets))
                    or (kind == "MINION" and (own[0].has_targets or own[0].targets))):
                return None
            options.append(own[0])
        if any((o.has_targets, o.targets) != (options[0].has_targets, options[0].targets) for o in options):
            return None
        ids = {e.id for e in members}
        id_values = {str(eid) for eid in ids}
        # Scan all observed numeric fields, including unlabelled protocol tags;
        # do not guess that an unfamiliar reference to a member is harmless.
        for entity in state.entities.values():
            if entity.id in ids or entity.zone in ("GRAVEYARD", "REMOVEDFROMGAME"):
                continue
            for key, value in entity.tags.items():
                if str(value) not in id_values:
                    continue
                if scarlet and entity.kind == "PLAYER":
                    # In the replay a 75-second timer happened to equal an
                    # entity ID; local 2166 points to the most recent draw.
                    if key == "TIMEOUT" and entity.id in state.players.values():
                        continue
                    if key == "2166" and entity.id == state.players.get(state.local_id) and str(value) in drawn:
                        continue
                return None
        position_words = r"流放|相邻|最[左右]|[左右][边侧]|手牌.{0,12}(?:位置|顺序)|(?:手牌|手中|持有).{0,15}(?:每.*回合|回合数|时间)|每.{0,8}回合.{0,15}(?:手牌|手中|持有)"
        if scarlet:
            position_words += r"|(?:刚|最近|最后).{0,6}抽到|抽到.{0,8}最后一张"
        for entity in state.entities.values():
            active = (entity.zone in ("PLAY", "SECRET") or entity.zone == "HAND" and entity.controller == state.local_id)
            if not active:
                continue
            if entity.num("OUTCAST") or entity.num("INFUSE") or entity.num("CORRUPT"):
                return None
            if entity.kind in ("GAME", "PLAYER", "HERO"):
                continue
            metadata = self.cards.get(entity.card_id)
            if not metadata or "OUTCAST" in metadata.get("mechanics", []) or re.search(position_words, plain_text(metadata.get("text", ""))):
                return None
        # Recompute final scores from the complete current option packet, not a
        # stale cached list or the already blocked subset from an earlier try.
        policy = (copy(self.policy) if isinstance(getattr(self, "policy", None), Policy)
                  else Policy(self.cards, getattr(getattr(self, "policy", None), "strategy", "balanced")))
        policy.choose(deepcopy(state))
        accepted = []
        for entity, option in zip(members, options):
            choices = [a for a in policy.last_candidates if a.kind == "play" and a.source == entity.id
                       and a.option_index == option.index and a.target == action.target and a.sub_index == -1]
            if len(choices) != 1 or choices[0].score <= 0 or choices[0].score != action.score:
                return None
            accepted.append(dict(source=entity.id, option_index=option.index, target=action.target,
                                 sub_index=-1, card_id=entity.card_id, kind="POWER", score=choices[0].score))
        if not any(a["source"] == action.source and a["option_index"] == action.option_index for a in accepted):
            return None
        return dict(generation=self.follower.generation, game=state.game_number, turn=state.turn,
                    options_id=state.options_id, options_version=state.options_version, profile=source.card_id,
                    planned_source=action.source, planned_option_index=action.option_index,
                    target=action.target, sub_index=-1, planned_score=action.score, allowed=accepted)

    @staticmethod
    def allowed_alternative_receipt(pending, sent):
        plan, action = pending.get("action_alternatives"), pending["action"]
        if (not isinstance(plan, dict) or action.kind != "play"
                or plan.get("profile") not in _PLAY_ALTERNATIVE_PROFILES
                or any(plan.get(key) != pending.get(key) for key in ("generation", "game", "turn"))
                or plan.get("options_version") != pending.get("version")
                or plan.get("options_id") != sent.get("options_id")
                or plan.get("options_version") != sent.get("options_version")
                or plan.get("planned_source") != action.source
                or plan.get("planned_option_index") != action.option_index
                or plan.get("target") != action.target or plan.get("sub_index") != action.sub_index
                or plan.get("planned_score") != action.score):
            return False
        allowed = plan.get("allowed")
        return (isinstance(allowed, list) and len(allowed) >= 2
                and any(isinstance(item, dict) and item.get("score") == action.score
                        and item.get("card_id") == plan["profile"]
                        and all(item.get(key) == sent.get(field) for key, field in
                                (("source", "source"), ("option_index", "index"), ("target", "target"),
                                 ("sub_index", "sub_index"), ("card_id", "card_id"), ("kind", "kind")))
                        for item in allowed))

    @staticmethod
    def unique_hand_minion_stats(wanted, same_name):
        """Distinct complete live stats can identify a same-name minion copy."""
        def values(entity):
            raw = [entity.tags.get(key) for key in ("COST", "ATK", "HEALTH")]
            damage = entity.tags.get("DAMAGE", "0")
            if (entity.kind != "MINION" or any(type(value) not in (str, int)
                    or not re.fullmatch(r"[0-9]+", str(value)) for value in [*raw, damage])):
                return None
            result = (int(raw[0]), int(raw[1]), int(raw[2])-int(damage))
            return result if result[2] > 0 else None
        wanted_values = values(wanted)
        return (wanted_values is not None and all(values(entity) is not None and values(entity) != wanted_values
                                                 for entity in same_name if entity.id != wanted.id))

    def battlecry_key(self, state, action):
        return (self.follower.generation, state.game_number, state.options_version, state.turn,
                action.source, action.target)

    def validate_battlecry_action(self, state, action):
        source = state.entity(action.source)
        expected_index = getattr(action, "option_index", -1)
        option = next((o for o in state.options if o.entity_id == action.source and o.legal
                       and (expected_index < 0 or o.index == expected_index)), None)
        if (not state.options_valid or not state.my_turn or state.complete or state.local_choice()
                or source.zone != "HAND" or source.kind != "MINION" or source.controller != state.local_id
                or not option or not option.has_targets or action.target not in option.targets):
            raise RuntimeError("战吼源手牌或目标不再合法，已停止输入")

    def battlecry_prompt_visible(self, scene, source):
        from .cards import plain_text
        def clean(text):
            # Target prompts omit 你的 and may add a conjunction. These UI
            # wording changes preserve the same complete effect and numbers.
            text = plain_text(text).replace("你的", "").replace("并使", "使")
            return re.sub(r"[^\w+/-]", "", text)
        raw = plain_text(self.cards.get(source.card_id).get("text", ""))
        if not raw.startswith("战吼"):
            return False
        wanted = clean(raw[2:])
        boxes = sorted([b for b in scene.boxes if .78 < b.x < 1 and .52 < b.y < .73], key=lambda b: (b.y, b.x))
        if (not 1 <= len(boxes) <= 3 or any(b.score < .9 for b in boxes)
                or max(b.y for b in boxes)-min(b.y for b in boxes) > .09):
            return False
        visible = clean("".join(b.text for b in boxes))
        return (len(wanted) >= 8 and len(visible) >= .85*len(wanted)
                and 0 <= len(wanted)-len(visible) <= 2 and wanted.endswith(visible))

    def finish_battlecry_target(self, state, action):
        stage = self.battlecry_placement
        self.follower.poll()
        self.verify_sent(state)
        if stage and self.battlecry_placement is None and self.pending and self.pending.get("confirmed"):
            return
        self.validate_battlecry_action(state, action)
        board = tuple(e.id for e in state.group(state.local_id, "PLAY") if e.kind in ("MINION", "LOCATION"))
        if (not stage or stage["key"] != self.battlecry_key(state, action)
                or stage["sent_version"] != state.sent_action_version or stage["board"] != board):
            raise RuntimeError("战吼待选阶段已变化，已停止输入")
        # Moving the arrow to a neutral edge exposes its contextual target text.
        neutral_pointer(self.driver)
        self.pause(.2)
        source = state.entity(action.source)
        scene = self.read_scene()
        if not self.battlecry_prompt_visible(scene, source):
            raise RuntimeError("未核对本次战吼待选目标提示，已停止输入")
        gray_scene = self.vision.read(self.last_frame.convert("L").convert("RGB"))
        if not self.battlecry_prompt_visible(gray_scene, source):
            raise RuntimeError("战吼待选提示的独立读取未确认，已停止输入")
        self.follower.poll()
        self.verify_sent(state)
        if self.battlecry_placement is None and self.pending and self.pending.get("confirmed"):
            return
        self.validate_battlecry_action(state, action)
        current_board = tuple(e.id for e in state.group(state.local_id, "PLAY") if e.kind in ("MINION", "LOCATION"))
        if (stage["key"] != self.battlecry_key(state, action) or stage["sent_version"] != state.sent_action_version
                or stage["board"] != current_board):
            raise RuntimeError("战吼目标点击前局面已变化，已停止输入")
        point = self.layout.entity_after_insertion(state, action.target, action.source, stage["position"])
        self.driver.click(point)
        self.emit("log", message="已核对战吼预览并按插入后队列选择目标", source=action.source,
                  target=action.target, position=stage["position"]+1, board=list(board), point=point)

    @staticmethod
    def is_assemble_choice(state, choice):
        return (bool(choice.source and state.entity(choice.source).num("ASSEMBLE_TARGET"))
                or any(state.entity(e).num(tag) for e in choice.entities
                       for tag in ("CRAFTABLE_FIRST_HALF_DBID", "CRAFTABLE_SECOND_HALF_DBID")))

    @staticmethod
    def assemble_text(text):
        from .cards import plain_text
        return re.sub(r"[^\w]", "", plain_text(text)).lower()

    def assemble_context(self, state, choice, action):
        """Bind the current server choice to its source and split card rules."""
        local_name = state.player_names.get(state.local_id)
        source = state.entities.get(choice.source)
        output = state.entities.get(source.num("ASSEMBLE_TARGET")) if source else None
        cards = [state.entities.get(e) for e in choice.entities]
        if (choice is not state.local_choice() or choice.kind != "GENERAL" or choice.done
                or not local_name or choice.player.strip() != local_name
                or choice.minimum != 1 or choice.maximum != 1
                or len(cards) != 4 or len(set(choice.entities)) != 4
                or not source or source.controller != state.local_id
                or "拼装" not in self.cards.get(source.card_id).get("text", "")
                or not output or output.controller != state.local_id or output.zone != "SETASIDE"
                or output.kind != "MINION" or output.num("CREATOR") != source.id
                or output.num("ASSEMBLED_MINION") or output.num("CRAFTABLE_OUTPUT_POWER") != 1
                or any(not c or c.controller != state.local_id or c.zone != "SETASIDE"
                       or c.kind != "MINION" or c.num("CREATOR") != source.id for c in cards)):
            raise RuntimeError("拼装缺少当前本方源实体和部件证据，已停止输入")
        def halves(card):
            parts = self.cards.get(card.card_id).get("text", "").split("&")
            if len(parts) != 2 or not all(self.assemble_text(p) for p in parts):
                raise RuntimeError("拼装卡牌缺少明确的两段效果，已停止输入")
            return tuple(self.assemble_text(p) for p in parts)
        donors = {}
        candidate_parts = {}
        for card in cards:
            flags = (card.num("CRAFTABLE_FIRST_HALF_DBID"), card.num("CRAFTABLE_SECOND_HALF_DBID"))
            if flags not in ((0, 1), (1, 0)):
                raise RuntimeError("拼装部件标记不完整，已停止输入")
            # Live choice 99 has FIRST_HALF=1, but the resulting card receives
            # SECOND_HALF=117030: this flag masks the other half of the donor.
            part = 0 if flags == (0, 1) else 1
            candidate_parts[card.id] = part
            donors.setdefault(card.card_id, []).append(part)
        if len(donors) != 2 or any(sorted(parts) != [0, 1] for parts in donors.values()):
            raise RuntimeError("拼装供体没有完整的上下部件对，已停止输入")
        donor_rules = {card_id: halves(next(c for c in cards if c.card_id == card_id)) for card_id in donors}
        base = halves(output)
        selected = state.entity(action.source)
        part = candidate_parts[selected.id]
        replacement = donor_rules[selected.card_id][part]
        if base[part] == replacement:
            raise RuntimeError("拼装替换前后文本相同，无法核对选择，已停止输入")
        expected = list(base)
        expected[part] = replacement
        return donor_rules, base, tuple(expected), selected.card_id, part

    def assemble_panel(self, scene, *, donors=True):
        """Read the six visible effect blocks; all click points come from OCR."""
        titles = [b for b in scene.boxes if self.assemble_text(b.text) == "选择一项替换"
                  and b.score >= .9 and .4 < b.x < .6 and .07 < b.y < .2]
        buttons = [b for b in scene.boxes if self.assemble_text(b.text) == "拼装"
                   and b.score >= .9 and .4 < b.x < .6 and .67 < b.y < .82]
        hides = [b for b in scene.boxes if self.assemble_text(b.text) == "隐藏"
                 and b.score >= .9 and .18 < b.x < .35 and .67 < b.y < .82]
        if (len(titles) != 1 or len(buttons) != 1 or len(hides) != 1
                or abs(titles[0].x-buttons[0].x) > .035
                or abs(buttons[0].y-hides[0].y) > .035):
            raise AssemblePanelNotRecognized("未核对拼装标题和专用按钮，已停止输入")
        columns = []
        for left, right in ((.2, .37), (.4, .57), (.6, .77)):
            parts, points = [], []
            for top, bottom in ((.38, .49), (.51, .63)):
                boxes = sorted([b for b in scene.boxes if left < b.x < right and top < b.y < bottom],
                               key=lambda b: (b.y, b.x))
                if (not boxes or len(boxes) > 3 or any(b.score < .9 for b in boxes)
                        or max(b.x for b in boxes)-min(b.x for b in boxes) > .04):
                    if donors or left == .4:
                        raise AssemblePanelNotRecognized("拼装效果文字不完整，已停止输入")
                    parts.append(""); points.append(None)
                    continue
                parts.append(self.assemble_text("".join(b.text for b in boxes)))
                points.append((boxes[0].x, boxes[0].y))
            columns.append((tuple(parts), tuple(points)))
        return columns, (buttons[0].x, buttons[0].y)

    def read_assemble_panel(self, *, donors=True):
        scene = self.read_scene()
        panel = self.assemble_panel(scene, donors=donors)
        gray_scene = self.vision.read(self.last_frame.convert("L").convert("RGB"))
        gray_panel = self.assemble_panel(gray_scene, donors=donors)
        indices = range(3) if donors else range(1, 2)
        if (any(panel[0][i][0] != gray_panel[0][i][0] for i in indices)
                or any(abs(a-b) > .015 for a, b in zip(panel[1], gray_panel[1]))):
            raise AssemblePanelNotRecognized("拼装效果的彩色与灰度读取不一致，已停止输入")
        return panel

    def execute_assemble_choice(self, state, choice, action):
        donor_rules, base, expected, selected, part = self.assemble_context(state, choice, action)
        key = (self.follower.generation, state.game_number, choice.id)
        if key in self.assemble_submitted:
            return  # Only a server receipt may finish it; never toggle the part again.
        columns, _ = self.read_assemble_panel()
        mapping = {}
        for card_id, rules in donor_rules.items():
            matches = [i for i in (0, 2) if columns[i][0] == rules]
            if len(matches) != 1:
                raise RuntimeError("拼装供体与可见效果未唯一对应，已停止输入")
            mapping[card_id] = matches[0]
        if len(set(mapping.values())) != 2 or columns[1][0] not in (base, expected):
            raise RuntimeError("拼装中央成品与当前部件不符，已停止输入")
        self.follower.poll()
        if choice.done or state.local_choice() is not choice:
            return
        if columns[1][0] == base:
            self.driver.click(columns[mapping[selected]][1][part])
            neutral_pointer(self.driver)
            self.pause(.45)
        # Selection is provisional. Confirm only after both independent reads
        # show precisely this replacement and the unchanged opposite half.
        for attempt in range(3):
            self.follower.poll()
            if choice.done or state.local_choice() is not choice:
                return
            try:
                after, button = self.read_assemble_panel(donors=False)
            except AssemblePanelNotRecognized:
                if attempt == 2:
                    raise
            else:
                if after[1][0] == expected:
                    self.follower.poll()
                    if choice.done or state.local_choice() is not choice:
                        return
                    self.driver.click(button)
                    self.assemble_submitted.add(key)
                    self.emit("log", message="已核对拼装部件并提交", choice_id=choice.id,
                              source=action.source, choice_source=choice.source,
                              half=part, expected=list(expected))
                    return
            self.pause(.35)
        raise RuntimeError("拼装成品预览未确认所选效果，已停止输入")

    def timeline_choice_point(self, state, choice, action):
        """Map Rewind's logged card IDs to its visible, non-card buttons."""
        cards = [state.entity(e) for e in choice.entities]
        local_name = state.player_names.get(state.local_id)
        if (choice.kind != "GENERAL" or choice.done or not local_name
                or choice.player.strip() != local_name or choice.minimum != 1 or choice.maximum != 1
                or len(cards) != 2 or {c.card_id for c in cards} != set(_TIMELINE_BUTTONS)
                or any(c.controller != state.local_id or c.zone != "SETASIDE" for c in cards)):
            raise RuntimeError("时间线选择缺少本方合法选项证据，已停止输入")
        wanted = _TIMELINE_BUTTONS[state.entity(action.source).card_id]
        scene = self.read_scene()
        titles = [b for b in scene.boxes if normalized(b.text) == "时间线" and b.score >= .9
                  and 0 < b.x < .5 and .5 < b.y < .9]
        # The screenshot must identify both buttons under this title. Positions
        # come from these OCR boxes; choice index 0 is NOT the left button.
        for title in titles:
            buttons = {}
            for box in scene.boxes:
                label = normalized(box.text)
                if not (0 < box.x < .5 and .02 < box.y-title.y < .15):
                    continue
                if label not in ("维持", "回溯", "回朔"):
                    continue
                if label == "回朔" or box.score < .8:
                    # Ornate 回溯 can read 回朔 in the downscaled full frame.
                    # Re-read its detected bounds, requiring exact text before
                    # accepting it. Never click the approximate spelling alone.
                    if box.score < .6 or not box.width or not box.height:
                        continue
                    bounds = (max(0, box.x-box.width*.8), max(0, box.y-box.height*1.3),
                              min(1, box.x+box.width*.8), min(1, box.y+box.height*1.3))
                    crop = self.vision.read_region(self.last_frame, bounds, scale=3)
                    matches = [b for b in crop.boxes if normalized(b.text) == "回溯" and b.score >= .8]
                    if len(matches) != 1:
                        continue
                    box, label = matches[0], "回溯"
                if box.score >= .8:
                    buttons.setdefault(label, []).append(box)
            if any(len(buttons.get(label, [])) != 1 for label in ("回溯", "维持")):
                continue
            rewind, keep = buttons["回溯"][0], buttons["维持"][0]
            if (rewind.x < title.x < keep.x and .04 < keep.x-rewind.x < .25
                    and abs(rewind.y-keep.y) < .04):
                box = buttons[wanted][0]
                self.emit("log", message="已核对时间线按钮："+wanted, choice_id=choice.id,
                          source=action.source, card_id=state.entity(action.source).card_id)
                return box.x, box.y
        raise TimelinePanelNotVisible("未核对时间线标题和回溯/维持按钮，已停止输入")

    def locate_hand(self, state, eid, coin_plan=None, alternative_plan=None):
        """Verify the zoomed card title before clicking, rather than trust a fan approximation."""
        hand = state.group(state.local_id, "HAND")
        wanted = state.entity(eid)
        index = next(i for i, card in enumerate(hand) if card.id == eid)
        same_name = [card for card in hand if card.name and normalized(card.name) == normalized(wanted.name)]
        duplicate = len(same_name) > 1
        allowed_coin = False
        allowed_alternative = False
        if coin_plan:
            intended = SimpleNamespace(kind="play", source=eid, target=0, sub_index=-1,
                                       option_index=coin_plan.get("planned_option_index", -1))
            allowed_coin = self.equivalent_coin_plan(state, intended) == coin_plan
        if alternative_plan:
            intended = SimpleNamespace(kind="play", source=eid, target=alternative_plan.get("target"),
                                       sub_index=alternative_plan.get("sub_index"),
                                       score=alternative_plan.get("planned_score"),
                                       option_index=alternative_plan.get("planned_option_index"))
            allowed_alternative = self.legal_alternative_plan(state, intended) == alternative_plan
        unique_stats = duplicate and self.unique_hand_minion_stats(wanted, same_name)
        if duplicate and not allowed_coin and not allowed_alternative and not unique_stats:
            self.emit("log", message="同名手牌缺少可区分实体的证据，禁止仅凭名称出牌", source=eid,
                      same_name_sources=[card.id for card in same_name])
            raise CardNotRecognized("无法在画面核对同名手牌实体“"+wanted.name+"”，已停止以防错牌")
        start = self.layout.entity(state, eid)
        candidates = [start]
        # The left part of each exposed card is most stable under the hand's fan transform.
        spread = min(.28, max(0, len(hand)-1)*.052)
        x = .46 + (index/max(1, len(hand)-1)-.5)*spread if len(hand)>1 else .48
        candidates.append((x, .925))
        candidates.extend((start[0]+dx, .95) for dx in (-.04, .04, -.08, .08))
        visited = []
        for candidate in candidates:
            if not .25 < candidate[0] < .72 or any(abs(candidate[0]-p[0])<.008 and abs(candidate[1]-p[1])<.01 for p in visited):
                continue
            visited.append(candidate)
            if getattr(getattr(self, "config", None), "backend", "windows") == "mumu":
                scene = self.touch_preview_scene(candidate)
            else:
                neutral_pointer(self.driver)
                self.pause(.12)
                self.driver.move(candidate)
                self.pause(.4)
                scene = self.read_scene()
            names = {normalized(card.name) for card in hand if card.name}
            def same_card(text):
                a, b = normalized(text), normalized(wanted.name)
                if a == b: return True
                score = SequenceMatcher(None, a, b).ratio()
                other = max((SequenceMatcher(None, a, n).ratio() for n in names if n != b), default=0)
                return score >= .82 and score-other >= .13
            # A spell's rules can name a different card in hand. A clear title
            # above those rules takes precedence over every fallback match.
            title_region = [b for b in scene.boxes if .45 < b.y < .86 and .2 < b.x < .8]
            exact_titles = [b for b in title_region if b.score >= .85 and b.height >= .025
                            and normalized(b.text) in names]
            top_title = min(exact_titles, key=lambda b: b.y, default=None)
            conflicting_title = top_title is not None and normalized(top_title.text) != normalized(wanted.name)
            title_height = max((b.height for b in title_region
                                if any(SequenceMatcher(None, normalized(b.text), n).ratio() >= .82 for n in names)), default=0)
            matches = [b for b in title_region if not conflicting_title
                       and b.height >= max(.014, title_height*.70) and same_card(b.text) and b.score > .60]
            alternative_matches = [b for b in matches if normalized(b.text) == normalized(wanted.name) and b.score >= .85]
            if allowed_alternative and alternative_matches:
                self.emit("log", message="画面核对事先允许的备选手牌集合", planned_source=eid,
                          allowed=alternative_plan["allowed"])
                return candidate
            if matches and (not duplicate or allowed_coin):
                box = max(matches, key=lambda b: b.height)
                self.emit("log", message="画面核对等价幸运币集合" if allowed_coin else "画面核对手牌："+wanted.name,
                          **({"planned_source": eid, "allowed": coin_plan["allowed"]} if allowed_coin
                             else {"entity": eid, "position": index+1}))
                # The enlarged card is only a preview; moving up to its title dismisses it.
                # Click the original, visually verified hand hitbox without moving away.
                return candidate
            exact_duplicate_title = any(normalized(box.text) == normalized(wanted.name) and box.score >= .85
                                        and box.height >= .03 for box in matches)
            if (not conflicting_title and (not duplicate or allowed_coin or unique_stats and exact_duplicate_title)
                    and self.verify_hover_stats(scene, wanted, hand)):
                self.emit("log", message="通过近似标题、完整短效果与三项当前数值核对手牌："+wanted.name,
                          entity=eid, position=index+1)
                return candidate
            if not conflicting_title and getattr(self, "cards", None) and getattr(self, "last_frame", None) is not None:
                rules = self.cards.get(wanted.card_id).get("text", "")
                if rules:
                    live_stats = None
                    raw = [wanted.tags.get(tag) for tag in ("COST", "ATK", "HEALTH")]
                    damage = wanted.tags.get("DAMAGE", "0")
                    if (wanted.kind == "MINION" and wanted.zone == "HAND"
                            and all(type(value) in (str, int) and re.fullmatch(r"[0-9]+", str(value))
                                    for value in [*raw, damage])):
                        live_stats = dict(cost=int(raw[0]), attack=int(raw[1]), health=int(raw[2])-int(damage))
                    titles = self.vision.read_hover_title(self.last_frame, scene, rules, wanted.name, live_stats)
                    recovered = [b for b in titles.boxes if .45 < b.y < .86 and .2 < b.x < .8
                                 and b.height >= max(.014, title_height*.70)
                                 and b.score >= .85 and same_card(b.text)]
                    if allowed_alternative and any(normalized(b.text) == normalized(wanted.name) for b in recovered):
                        self.emit("log", message="规则锚点定位后核对事先允许的备选手牌集合", planned_source=eid,
                                  allowed=alternative_plan["allowed"])
                        return candidate
                    if recovered and (not duplicate or allowed_coin):
                        box = max(recovered, key=lambda b: b.score)
                        self.emit("log", message="规则锚点定位后核对等价幸运币集合" if allowed_coin else "规则锚点定位后核对手牌："+wanted.name,
                                  title=box.text, confidence=round(box.score, 4),
                                  **({"planned_source": eid, "allowed": coin_plan["allowed"]} if allowed_coin
                                     else {"entity": eid, "position": index+1}))
                        return candidate
            if not conflicting_title and (not duplicate or allowed_coin) and self.verify_hover_rules(scene, wanted, hand):
                self.emit("log", message="通过放大牌面效果核对长卡名："+wanted.name, entity=eid, position=index+1)
                return candidate
            screenshot = None
            if self.session_file and getattr(self, "last_frame", None) is not None:
                path = self.session_file.with_name(
                    f"{self.session_file.stem}-game{state.game_number}-turn{state.turn}-source-{eid}-try{len(visited)}.png")
                self.last_frame.save(path)
                screenshot = path.name
            self.emit("log", message="调整手牌识别位置", wanted=wanted.name, point=candidate,
                      screenshot=screenshot,
                      labels=[b.text for b in scene.boxes if .50 < b.y < .94 and .2 < b.x < .8])
            # Infer the horizontal correction from whichever neighbouring card was zoomed.
            seen = [(b, i) for b in ([top_title] if top_title else title_region) for i, card in enumerate(hand)
                    if card.name and normalized(b.text) == normalized(card.name)]
            if seen:
                box, actual = max(seen, key=lambda item: (item[0].height, -abs(item[1]-index)))
                correction = (index-actual)*max(.025, spread/max(1, len(hand)-1))
                candidates.insert(len(visited), (candidate[0]+correction, candidate[1]))
            if len(visited) >= 6: break
        neutral_pointer(self.driver)
        self.read_scene(save=True)
        raise CardNotRecognized("无法在画面核对手牌“"+wanted.name+"”，已停止以防错牌")

    def verify_hover_stats(self, scene, wanted, hand):
        """Require title, complete short rules and live minion stats together."""
        from .cards import plain_text
        if (wanted.kind != "MINION" or wanted.zone != "HAND" or not getattr(self, "cards", None)
                or getattr(self, "last_frame", None) is None):
            return False
        live = {}
        for name, tag in (("cost", "COST"), ("attack", "ATK"), ("health", "HEALTH")):
            raw = wanted.tags.get(tag)
            if type(raw) not in (str, int) or not re.fullmatch(r"[0-9]+", str(raw)):
                return False
            live[name] = int(raw)
        damage = wanted.tags.get("DAMAGE", "0")
        if type(damage) not in (str, int) or not re.fullmatch(r"[0-9]+", str(damage)):
            return False
        live["health"] -= int(damage)
        if live["health"] <= 0:
            return False
        clean = lambda s: re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", plain_text(s).lower())
        raw_rules = self.cards.get(wanted.card_id).get("text", "")
        rules = clean(raw_rules)
        if not 2 <= len(rules) < 15 or "\n" in raw_rules.strip():
            return False
        wanted_name = normalized(wanted.name)
        other_names = {normalized(c.name) for c in hand if c.name} - {wanted_name}
        titles = []
        for box in scene.boxes:
            if not (.2 < box.x < .8 and .45 < box.y < .86 and box.height >= .03
                    and .025 <= box.width <= .25 and box.score >= .60):
                continue
            name = normalized(box.text)
            score = SequenceMatcher(None, name, wanted_name).ratio()
            other = max((SequenceMatcher(None, name, n).ratio() for n in other_names), default=0)
            if score < 2/3 or score-other < .15:
                continue
            if box.score >= .80:
                titles.append(box)
            elif callable(getattr(self.vision, "read_hover_title_detail", None)):
                # A low-resolution title locates the crop, but cannot authorize
                # input. Re-read that same title at full resolution in color and
                # grayscale, then require all original independent evidence.
                detail = self.vision.read_hover_title_detail(self.last_frame, box)
                if len(detail.boxes) != 1:
                    continue
                title = detail.boxes[0]
                name = normalized(title.text)
                score = SequenceMatcher(None, name, wanted_name).ratio()
                other = max((SequenceMatcher(None, name, n).ratio() for n in other_names), default=0)
                if title.score >= .80 and score >= 2/3 and score-other >= .15:
                    anchored = copy(box)
                    anchored.text, anchored.score = title.text, title.score
                    titles.append(anchored)
        bodies = [b for b in scene.boxes if .2 < b.x < .8 and .6 < b.y < .91
                  and .024 <= b.height <= .06 and .015 <= b.width <= .25
                  and b.score >= .90 and clean(b.text) == rules]
        for title in titles:
            for body in bodies:
                if abs(title.x-body.x) >= .035 or not .06 <= body.y-title.y <= .16:
                    continue
                # A matching keyword inside a longer visible rules block is not
                # the complete single-line effect required by this fallback.
                if any(b is not body and abs(b.x-body.x) < .06 and title.y+.055 < b.y < .91
                       and b.height >= .024 and b.score > .65 for b in scene.boxes):
                    continue
                stats = self.vision.read_hover_stats(self.last_frame, body.x, title.y)
                if isinstance(stats, dict) and all(type(stats.get(k)) is int for k in live) and stats == live:
                    return True
        return False

    def verify_hover_rules(self, scene, wanted, hand):
        """Use enlarged rules, requiring an independent title for shorter text."""
        from .cards import plain_text
        if not getattr(self, "cards", None):
            return False
        clean = lambda s: re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", plain_text(s).lower())
        wanted_rules = clean(self.cards.get(wanted.card_id).get("text", ""))
        if len(wanted_rules) < 15:
            return False
        short_rules = len(wanted_rules) < 25
        titles = []
        if short_rules:
            wanted_name = normalized(wanted.name)
            other_names = {normalized(c.name) for c in hand if c.name} - {wanted_name}
            name_scores = lambda text: (SequenceMatcher(None, normalized(text), wanted_name).ratio(),
                                        max((SequenceMatcher(None, normalized(text), name).ratio()
                                             for name in other_names), default=0))
            candidates = [b for b in scene.boxes if .2 < b.x < .8 and .45 < b.y < .86
                          and b.score > .65 and b.height >= .014 and .025 <= b.width <= .30
                          and max(name_scores(b.text)) >= .70]
            title_height = max((b.height for b in candidates), default=0)
            titles = [b for b in candidates if b.height >= title_height*.70
                      and name_scores(b.text)[0] >= .70
                      and name_scores(b.text)[0]-name_scores(b.text)[1] >= .15]
            if not titles:
                return False
        boxes = [b for b in scene.boxes if .2 < b.x < .8 and .45 < b.y < .94
                 and b.score > .65 and b.height >= .012 and .025 <= b.width <= .30
                 and len(clean(b.text)) >= (2 if short_rules else 4) and b not in titles]
        # Never assemble a match from separate hand cards or unrelated board
        # labels. Only one spatially coherent enlarged rules column is evidence.
        groups = []
        for anchor in boxes:
            column = sorted((b for b in boxes if abs(b.x-anchor.x) < .065), key=lambda b: b.y)
            group = []
            for box in column:
                if group and (box.y-group[-1].y > .06 or box.y-group[0].y > .24):
                    groups.append(group)
                    group = []
                group.append(box)
            if group:
                groups.append(group)
        for group in groups:
            # Normal unhovered cards lie at the bottom edge; a lone thin OCR
            # line is insufficient evidence of an enlarged card face.
            if min(b.y for b in group) >= .86:
                continue
            if len(group) == 1 and group[0].height < .035:
                continue
            if len(group) > 1 and max(b.y for b in group)-min(b.y for b in group) < .02:
                continue
            if short_rules:
                # The approximate title is independent evidence only when it
                # belongs to this same enlarged card, above its rules column.
                center = sum(b.x for b in group)/len(group)
                top, bottom = min(b.y for b in group), max(b.y for b in group)
                if not any(abs(title.x-center) < .065 and 0 < top-title.y <= .15
                           and bottom-title.y <= .24 for title in titles):
                    continue
            visible = clean("".join(b.text for b in group))
            def similarity(rules):
                if not rules or not visible:
                    return 0, 0, 0
                matcher = SequenceMatcher(None, rules, visible, autojunk=False)
                matched = sum(block.size for block in matcher.get_matching_blocks())
                return matched / len(rules), matched / len(visible), matched / max(len(rules), len(visible))
            coverage, precision, score = similarity(wanted_rules)
            if coverage < .90 or precision < .60:
                continue
            # Short competing rules still count. Comparing complete block fit,
            # rather than coverage alone, avoids treating a common short phrase
            # inside a long card as equally strong evidence for that short card.
            other = max((similarity(clean(self.cards.get(c.card_id).get("text", "")))[2]
                         for c in hand if c.card_id != wanted.card_id), default=0)
            if score-other >= .15:
                return True
        return False

    def do_mulligan(self, state, choice):
        key = (self.follower.generation, state.game_number, choice.id)
        if key in self.mulligan_done:
            self.status("换牌已提交", "等待双方确认")
            return
        scene = self.read_scene(save=True)
        confirm = scene.find("确认", "确定", y_min=.6)
        if not confirm:
            self.status("起手换牌", "等待起手牌与确认按钮")
            return
        candidates = [e.id for e in state.mulligan_slots(choice)]
        if not candidates: return
        replace = self.policy.mulligan(state, choice)
        self.status("起手换牌", "保留低费启动牌，替换不合适的高费牌")
        for eid in replace:
            if eid in candidates:
                self.driver.click(self.layout.choice(candidates.index(eid), len(candidates), mulligan=True))
                self.pause(.25)
        self.driver.click(confirm)
        self.mulligan_done.add(key)
        self.emit("log", message="提交换牌", replace=[state.entity(e).name for e in replace])
        self.last_progress = time.monotonic()
        self.pause(2)

    def do_choice(self, state, choice):
        key = (self.follower.generation, state.game_number, choice.id)
        attempts = self.choice_attempts.get(key, 0)
        if attempts >= 3:
            raise RuntimeError("发现/抉择未得到确认，已停止输入")
        if not choice.entities: return
        self.pause(.8)
        action = self.policy.choose(state)
        if not action or action.kind != "choice":
            raise RuntimeError("当前发现/抉择缺少策略支持")
        self.status("发现 / 抉择", action.reason)
        try:
            self.execute(state, action)
        except TimelinePanelNotVisible:
            now = time.monotonic()
            if self.timeline_wait is None or self.timeline_wait[0] != key:
                self.timeline_wait = (key, now)
            if now - self.timeline_wait[1] >= 12:
                raise
            self.status("等待动画", "等待时间线面板显示回溯和维持按钮")
            return  # Next tick polls the log before evaluating the choice again.
        self.timeline_wait = None
        self.choice_attempts[key] = attempts+1
        self.emit("log", message=action.reason, action=asdict(action))
        self.pending = None
        self.last_progress = time.monotonic()
        self.pause(1)
        self.follower.poll()
        if (not choice.done and not self.is_assemble_choice(state, choice)
                and not any(state.entity(e).card_id in _TIMELINE_BUTTONS for e in choice.entities)):
            scene = self.read_scene()
            confirm = scene.find("确认", "确定", y_min=.65)
            if confirm:
                self.driver.click(confirm)
                self.pause(.7)
