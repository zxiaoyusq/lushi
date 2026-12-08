"""Normal Arena navigation and visible-card drafting, sharing the battle engine."""
from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
import json
import re
import time
import numpy as np

from .config import DATA, latest_session
from .backend import arena_data_root
from .cards import plain_text
from .driver import CursorNotSettled, PointOccluded, neutral_pointer
from .vision import Scene, TextBox, normalized


CLASS_NAMES = {
    "法师": "MAGE", "圣骑士": "PALADIN", "猎人": "HUNTER", "牧师": "PRIEST",
    "萨满祭司": "SHAMAN", "萨满": "SHAMAN", "术士": "WARLOCK", "战士": "WARRIOR",
    "潜行者": "ROGUE", "盗贼": "ROGUE", "德鲁伊": "DRUID", "恶魔猎手": "DEMONHUNTER",
    "死亡骑士": "DEATHKNIGHT",
}


class CardNameResolver:
    def __init__(self, cards):
        self.names = {}
        self.lengths = defaultdict(list)
        for card in cards.by_id.values():
            if card.get("type") not in ("MINION", "SPELL", "WEAPON", "LOCATION"):
                continue
            name = normalized(card.get("name", ""))
            if not name:
                continue
            old = self.names.get(name)
            if old is None or (bool(card.get("collectible")), card.get("dbfId", 0)) > (bool(old.get("collectible")), old.get("dbfId", 0)):
                self.names[name] = card
        for name in self.names:
            self.lengths[len(name)].append(name)

    @lru_cache(maxsize=4096)
    def resolve(self, text):
        text = normalized(text)
        if text in self.names:
            return self.names[text]
        if len(text) < 3 or len(text) > 18:
            return None
        ranked = sorted(((SequenceMatcher(None, text, name).ratio(), name)
                         for size in (len(text)-1, len(text), len(text)+1)
                         for name in self.lengths[size] if self.names[name].get("collectible")), reverse=True)
        if not ranked or ranked[0][0] < .82 or (len(ranked) > 1 and ranked[0][0]-ranked[1][0] < .10):
            return None
        return self.names[ranked[0][1]]

    def resolve_keyword_rules(self, title, rules):
        """A near title needs exact, complete rules with multiple keywords.

        A lone keyword, partial longer rules or an ambiguous name is insufficient.
        This is separate from the unchanged general fuzzy-name threshold.
        """
        title, rules = normalized(title), normalized(plain_text(rules))
        keywords = ("吸血", "圣盾", "嘲讽", "剧毒", "突袭", "冲锋", "风怒", "复生", "潜行")
        if (len(title) < 4 or not 4 <= len(rules) < 10
                or sum(word in rules for word in keywords) < 2):
            return None
        ranked = []
        for name, card in self.names.items():
            if (card.get("collectible") and card.get("type") == "MINION"
                    and normalized(plain_text(card.get("text", ""))) == rules):
                ranked.append((SequenceMatcher(None, title, name).ratio(), card))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < .75 or (len(ranked) > 1 and ranked[0][0]-ranked[1][0] < .15):
            return None
        return ranked[0][1]

    def resolve_printed_stats(self, title, rules, stats):
        """Combine a near title with all three visible numbers and complete rules."""
        title, rules = normalized(title), normalized(plain_text(rules))
        if (len(title) < 3 or not rules or not isinstance(stats, dict)
                or any(type(stats.get(key)) is not int for key in ("cost", "attack", "health"))):
            return None
        ranked = []
        for name, card in self.names.items():
            if (card.get("collectible") and card.get("type") == "MINION"
                    and all(card.get(key) == stats[key] for key in ("cost", "attack", "health"))
                    and normalized(plain_text(card.get("text", ""))) == rules):
                ranked.append((SequenceMatcher(None, title, name).ratio(), card))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < 2/3 or (len(ranked) > 1 and ranked[0][0]-ranked[1][0] < .15):
            return None
        return ranked[0][1]

    def resolve_rules(self, title, rules):
        """Use the visible rules as independent evidence when title OCR is ambiguous."""
        clean = lambda s: re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", plain_text(s).lower())
        title, rules = clean(title), clean(rules)
        if len(title) < 2 or len(rules) < 10:
            return None
        ranked = []
        for name, card in self.names.items():
            if not card.get("collectible") or abs(len(name)-len(title)) > 3:
                continue
            name_score = SequenceMatcher(None, title, clean(name)).ratio()
            if name_score < .50:
                continue
            body_score = SequenceMatcher(None, rules, clean(card.get("text", ""))).ratio()
            if body_score >= .75:
                ranked.append((body_score*.65+name_score*.35, card))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked or ranked[0][0] < .80 or (len(ranked)>1 and ranked[0][0]-ranked[1][0] < .10):
            return None
        return ranked[0][1]


class ArenaController:
    def __init__(self, engine):
        from .draft import DraftAdvisor
        self.engine = engine
        self.resolver = CardNameResolver(engine.cards)
        self.advisor = DraftAdvisor(engine.cards)
        data_root = arena_data_root(engine.config, DATA)
        self.path = data_root / "arena-state.json"
        self.entries = 0
        self.entry_pending = False
        self.waiting_at = time.monotonic()
        self.pick_retried = False
        self.last_fingerprint = ""
        self.reward_opened = False
        self.reward_targets = []
        self.reward_revealed = []
        self.reward_waiting_at = time.monotonic()
        self.weekly_notice_attempts = 0
        self.start_input_failures = 0
        self.goal_active = bool(getattr(engine.config, "arena_ticket_goal", 0))
        self.ticket_task = None
        self.input_lock = None
        if self.goal_active:
            from .arena_task import ArenaTicketTask
            self.ticket_task = ArenaTicketTask(getattr(engine, "log_install_dir", engine.config.install_dir),
                                               engine.config.arena_task_id, engine.config.arena_ticket_goal,
                                               data_root=data_root)
            progress = self.ticket_task.progress()
            self.entries, self.entry_pending = progress["confirmed"], progress["pending"]
            if self.entry_pending:
                self.waiting_at = time.monotonic()
        else:
            from .arena_task import ArenaInputLock, read_task_progress
            self.input_lock = ArenaInputLock(data_root=data_root)
            try:
                task_id = getattr(engine.config, "arena_task_id", "")
                progress = read_task_progress(task_id, data_root=data_root) if task_id else None
                if progress and progress["pending"]:
                    raise RuntimeError("原通票任务有待确认入场，不能切换普通局数模式；请续跑原通票任务核对回执")
            except BaseException:
                self.close()
                raise
        self.data = {"deck": [], "hero_class": "", "pending": None, "hero_pending": False}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw.get("deck"), list):
                    self.data.update(raw)
            except (ValueError, OSError):
                pass
        self.resuming_pick = bool(self.data.get("pending"))
        reward = self.data.get("reward_state", {})
        if isinstance(reward, dict) and reward.get("opened") is True:
            targets = reward.get("targets", [])
            revealed = reward.get("revealed", [])
            if (isinstance(targets, list) and (not targets or 2 <= len(targets) <= 5)
                    and all(self.safe_reward_point(point) for point in targets)
                    and isinstance(revealed, list)):
                self.reward_opened = True
                self.reward_targets = [tuple(point) for point in targets]
                self.reward_revealed = [point for point in self.reward_targets if list(point) in revealed]

    def close(self):
        if self.ticket_task is not None:
            self.ticket_task.close()
        if self.input_lock is not None:
            self.input_lock.close()

    def ticket_progress(self):
        if self.ticket_task is not None:
            return self.ticket_task.progress()
        return {"task_id": "", "target": self.engine.config.arena_entries, "confirmed": self.entries,
                "pending": self.entry_pending, "completed": False}

    @staticmethod
    def ticket_balance(scene):
        readings = [(box, int(match[1])) for box in scene.boxes
                    if box.x > .65 and box.score >= .85
                    and (match := re.fullmatch(r"\s*([0-9]+)\s*张?\s*通票\s*", box.text))]
        # Current clients show the balance above the entry price. Never treat
        # the separate one-ticket price as a conflicting or available balance.
        upper = [(box, value) for box, value in readings if box.y < .72]
        counts = {value for box, value in (upper or readings)}
        return next(iter(counts)) if len(counts) == 1 else None

    @staticmethod
    def ticket_payment(scene, read_cost=None):
        explicit = [box for box in scene.boxes if box.score >= .85
                    and box.x > .65 and box.y >= .72 and normalized(box.text) == "使用通票"]
        if len(explicit) == 1:
            return (explicit[0].x, explicit[0].y), "使用通票"
        if explicit:
            return None
        prices = []
        for label in scene.boxes:
            if label.score < .85 or not (.65 < label.x < .9 and .72 <= label.y <= .9):
                continue
            text = normalized(label.text)
            if text in ("1通票", "1张通票"):
                prices.append(((label.x, label.y), "1通票"))
            elif text == "通票":
                numbers = [box for box in scene.boxes if re.fullmatch(r"[0-9]+", normalized(box.text))
                           and abs(box.x - label.x) <= .04 and .03 <= label.y - box.y <= .10]
                if len(numbers) == 1 and normalized(numbers[0].text) == "1" and numbers[0].score >= .85:
                    prices.append(((label.x, label.y), "1通票"))
                elif (scene.kind == "arena_entry" and callable(read_cost)
                      and (not numbers or (len(numbers) == 1 and normalized(numbers[0].text) == "1"))):
                    # Full-frame OCR can omit the small price. Read its original
                    # pixels if omitted or a weak 1 needs independent confirmation.
                    cost = read_cost((label.x, label.y))
                    if type(cost) is int and cost == 1:
                        prices.append(((label.x, label.y), "1通票"))
        return prices[0] if len(prices) == 1 else None

    @staticmethod
    def conflicting_ticket_price(scene):
        """A clear different price is not an animation/OCR retry candidate."""
        labels = [b for b in scene.boxes if b.score >= .85
                  and .65 < b.x < .9 and .72 <= b.y <= .9]
        explicit_button = any(normalized(b.text) == "使用通票" for b in labels)
        for label in labels:
            text = normalized(label.text)
            if "金币" in text or (not explicit_button and re.fullmatch(r"[0-9]+张?通票", text)
                                 and text not in ("1通票", "1张通票")):
                return True
            if text == "通票" and any(
                    b.score >= .85 and re.fullmatch(r"[0-9]+", normalized(b.text))
                    and normalized(b.text) != "1" and abs(b.x-label.x) <= .04
                    and .03 <= label.y-b.y <= .10 for b in scene.boxes):
                return True
        return False

    def entry_evidence(self, scene):
        """Re-capture at most two frames before any reservation or payment input.

        Conflicting digits in one frame remain rejected. A later frame must
        independently pass the unchanged price and balance checks; a clear
        multi-ticket/coin price is never overridden by the narrow local crop.
        """
        e = self.engine
        for attempt in range(3):
            if scene.kind != "arena_entry" or scene.find("地下竞技场", y_max=.18):
                raise RuntimeError("无法确认竞技场入场按钮：重新取图后入口状态已变化")
            tickets_before = self.ticket_balance(scene)
            if tickets_before is None or tickets_before < 1:
                raise RuntimeError("未明确识别到可用竞技场通票，已停止入场以等待核对")
            if self.conflicting_ticket_price(scene):
                raise RuntimeError("无法确认竞技场入场按钮：识别到不同价格")
            cost_reader = getattr(e.vision, "read_ticket_cost", None)
            frame = getattr(e, "last_frame", None)
            local_costs = []

            def read_cost(point):
                cost = cost_reader(frame, point)
                local_costs.append(cost)
                return cost

            payment = self.ticket_payment(
                scene, read_cost if callable(cost_reader) and frame is not None else None)
            if payment:
                return tickets_before, payment
            if (attempt == 2 or any(type(cost) is int and cost != 1 for cost in local_costs)):
                break
            e.status("竞技场入场", f"入场价格证据不足，重新取图核对（{attempt+1}/2）")
            e.pause(.6)
            scene = e.read_scene()
        raise RuntimeError("无法确认竞技场入场按钮")

    def reconcile_ticket_task(self, scene):
        if self.ticket_task is None:
            return False
        e = self.engine
        before = self.entries
        self.ticket_task.reconcile()
        progress = self.ticket_task.progress()
        self.entries, self.entry_pending = progress["confirmed"], progress["pending"]
        if self.entries > before:
            e.emit("log", message="已通过新轮次回执确认通票入场", entries=self.entries,
                   entry_limit=progress["target"], draft_id=self.ticket_task.data["entries"][-1]["draft_id"])
        if progress["completed"]:
            e.status("已完成", f"本任务已使用 {self.entries} 张通票，全部轮次已结算领奖")
            e.stop_event.set()
            return True
        if self.entry_pending and scene.kind in ("arena_heroes", "arena_draft", "arena_ready"):
            if time.monotonic() - self.waiting_at > 20:
                raise RuntimeError("通票点击后尚未取得新轮次回执，已保留待确认记录，禁止再次入场")
            e.status("竞技场入场", "等待新轮次回执，通票操作已持久化")
            e.pause(.5)
            return True
        if scene.kind in ("arena_heroes", "arena_draft", "arena_ready"):
            balance = self.ticket_balance(scene)
            if balance is not None:
                self.ticket_task.corroborate_balance(balance)
        return False

    def save(self):
        self.data["reward_state"] = {"opened": self.reward_opened,
                                     "targets": self.reward_targets, "revealed": self.reward_revealed}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.path)

    def click(self, point, wait=1.5):
        self.engine.driver.click(point)
        neutral_pointer(self.engine.driver)
        self.engine.pause(wait)
        self.engine.last_progress = time.monotonic()

    def tick(self, scene, state):
        e = self.engine
        if scene.kind != "arena_ready":
            self.start_input_failures = 0
        if scene.kind == "weekly_notice":
            point = scene.weekly_notice_dismiss
            if point is None:
                raise RuntimeError("每周任务通知的三列布局或空白关闭区域未确认，已停止以避免误点任务")
            if self.weekly_notice_attempts >= 2:
                raise RuntimeError("已尝试关闭每周任务通知 2 次，下一帧仍未确认离开，已停止以避免重复输入")
            self.weekly_notice_attempts += 1
            e.status("关闭通知", f"关闭每周任务通知（{self.weekly_notice_attempts}/2），下一帧重新识别")
            self.click(point, 1)
            return True
        self.weekly_notice_attempts = 0
        if self.reconcile_ticket_task(scene):
            return True
        confirm = scene.find("选择", exact=True, y_min=.65, x_min=.35, x_max=.62)
        hero_confirm = (scene.kind in ("unknown", "arena_heroes")
                        and confirm and self.data.get("hero_pending") is True
                        and self.data.get("hero_class") in CLASS_NAMES.values()
                        and scene.find("英雄技能"))
        if scene.kind in ("arena_entry", "arena_heroes", "arena_draft", "arena_ready", "hub",
                          "decks", "mode_menu", "landing"):
            self.clear_rewards()
        if scene.kind in ("arena_entry", "arena_draft", "arena_ready", "hub") and self.data.get("hero_pending"):
            self.data["hero_pending"] = False
            self.save()
        if scene.kind == "arena_heroes":
            # The selected hero's preview can retain the same heading. Confirm
            # only our recorded hero pick, never a pending card from an old run.
            if hero_confirm:
                e.status("竞技场确认", "确认已评估的职业")
                self.click(confirm, 2)
                return True
            scene = self.recover_hero_choices(scene)
            classes = self.hero_choices(scene)
            # Entry animations can expose the heading before all labels settle.
            # Retry only two fresh frames; every frame must independently pass
            # the same exact class, heading and three-column checks.
            for attempt in range(2):
                if len(classes) == 3:
                    break
                e.pause(.4)
                scene = e.read_scene(save=attempt == 1)
                scene = self.recover_hero_choices(scene)
                classes = self.hero_choices(scene) if scene.kind == "arena_heroes" else []
            if len(classes) != 3:
                raise RuntimeError("竞技场职业选择尚未识别出完整三个英雄，已保存画面")
            if self.data["deck"] or self.data.get("pending") or not self.data.get("hero_pending"):
                # Three visible offered heroes prove a new empty draft. The
                # flag preserves an already picked hero through its animation.
                self.data.update(deck=[], hero_class="", pending=None, hero_pending=False)
                self.last_fingerprint = ""
                self.save()
        if scene.find("包含卡牌") and scene.find("选择", exact=True, y_min=.65) and not self.data.get("pending"):
            e.status("竞技场选牌", "关闭未提交的组合预览并重新完整评估")
            self.click((.645, .54), .8)
            return True
        if scene.kind in ("decks", "mode_menu"):
            back = scene.find("返回", exact=True, x_min=.6, y_min=.8)
            if not back:
                raise RuntimeError("请先返回炉石主菜单或普通竞技场，再启动竞技场模式")
            e.status("进入竞技场", "返回主菜单以切换到普通竞技场")
            self.click(back, 2)
            return True
        if confirm and (self.data.get("pending") or hero_confirm):
            e.status("竞技场确认", "确认已评估的职业或卡牌")
            self.click(confirm, 2)
            return True
        if scene.kind == "hub":
            if not self.goal_active and e.stats["games"] >= e.config.max_games:
                e.status("已完成", "竞技场对局已完成并返回主菜单")
                e.stop_event.set()
                return True
            entry = scene.find("竞技模式", "竞技场", exact=True, x_min=.3, x_max=.7, y_min=.2, y_max=.7)
            if entry:
                if e.navigation_tries >= 3:
                    raise RuntimeError("尝试打开竞技模式 3 次后仍未确认页面跳转，已停止以避免重复输入。")
                e.status("进入竞技场", f"打开普通竞技场（第 {e.navigation_tries + 1} 次）")
                self.click(entry, 2)
                e.navigation_tries += 1
                return True
            raise RuntimeError("主菜单未识别到普通竞技场入口，请确认游戏模式入口已加载")
        if scene.kind == "landing":
            start = scene.find("点击开始")
            if not start:
                e.status("等待炉石界面", "正在等待启动按钮")
                e.pause(.7)
                return True
            if e.navigation_tries >= 3:
                raise RuntimeError("尝试进入炉石 3 次后仍未确认离开「点击开始」页，已停止以避免重复输入。")
            e.status("进入竞技场", f"从炉石启动页继续（第 {e.navigation_tries + 1} 次）")
            self.click(start, 2)
            e.navigation_tries += 1
            return True
        if scene.kind == "arena_rewards":
            if not self.reward_opened:
                e.status("竞技场奖励", "打开本轮奖励宝箱")
                self.click((.49, .52), 0)
                self.reward_opened = True
                self.reward_waiting_at = time.monotonic()
                self.save()
                e.pause(2.5)
                return True
        if (self.reward_opened and state and state.complete and state.game_type == "GT_ARENA"
                and scene.kind in ("unknown", "arena_rewards")):
            done = scene.find("完成", "领取", exact=True, y_min=.75, x_min=.35, x_max=.65)
            if (not done and 2 <= len(self.reward_targets) <= 5
                    and all(point in self.reward_revealed for point in self.reward_targets)):
                # The two-reward layout puts its final button between the cards.
                # This cannot grant reward permission or identify a fresh token.
                central = [box for box in scene.boxes if normalized(box.text) == "完成"
                           and box.score >= .90 and .35 <= box.x <= .65 and .35 <= box.y <= .65]
                if len(central) == 1:
                    done = (central[0].x, central[0].y)
            if done:
                e.status("竞技场奖励", "确认本轮奖励")
                self.click(done, 2.5)
                return True
            if not self.reward_targets:
                points = self.reward_tokens(getattr(e, "last_frame", None))
                if (2 <= len(points) <= 5 and all(self.safe_reward_point(point) for point in points)
                        and all(abs(a[0]-b[0]) > .10 or abs(a[1]-b[1]) > .10
                                for i, a in enumerate(points) for b in points[i+1:])):
                    self.reward_targets = [tuple(point) for point in points]
                    self.save()
                else:
                    if time.monotonic()-self.reward_waiting_at > 20:
                        raise RuntimeError("未确认奖励区域，已停止以避免误点入场按钮")
                    e.status("竞技场奖励", "等待中央奖励区域出现")
                    e.pause(.5)
                    return True
            remaining = [point for point in self.reward_targets if point not in self.reward_revealed]
            if remaining:
                point = remaining[0]
                # Record before input: an interrupted/restarted process may skip
                # an attempted token, but must never click a second time or add
                # a newly glowing entry button to the original reward set.
                self.reward_revealed.append(point)
                self.save()
                e.status("竞技场奖励", "揭示已获得的本轮奖励")
                self.click(point, 2)
                return True
            # Let menu_tick use its central neutral continuation point. In
            # particular, do not detect new blue objects after all tokens.
            return False
        if scene.kind == "arena_entry":
            if not self.goal_active and e.stats["games"] >= e.config.max_games:
                e.status("已完成", "竞技场对局已结算")
                e.stop_event.set()
                return True
            if scene.find("地下竞技场", y_max=.18):
                raise RuntimeError("当前是地下竞技场；请选择普通竞技场后继续")
            if self.entry_pending:
                if time.monotonic()-self.waiting_at > 20:
                    raise RuntimeError("入场后没有出现英雄选择，已停止，避免重复消耗通票")
                e.status("竞技场入场", "等待通票扣除与英雄选择")
                e.pause(.5)
                return True
            if self.ticket_task is not None and self.ticket_task.complete_at_entry():
                e.status("已完成", f"本任务已使用 {self.entries} 张通票，全部轮次已结算领奖")
                e.stop_event.set()
                return True
            entry_limit = e.config.arena_ticket_goal if self.goal_active else e.config.arena_entries
            if self.entries >= entry_limit:
                if e.config.arena_entries == 0:
                    message = "当前在竞技场入场页，通票上限为 0，只能续打已有轮次。若要用现有通票新开一轮，请将上限设为 1 后重试。"
                else:
                    message = f"本次已使用 {self.entries} 张通票，达到入场上限。"
                e.status("已停止", message)
                e.stop_event.set()
                return True
            tickets_before, payment = self.entry_evidence(scene)
            ticket, label = payment
            if self.ticket_task is not None:
                self.ticket_task.reserve(tickets_before, label)
            else:
                self.entries += 1
            self.entry_pending, self.waiting_at = True, time.monotonic()
            self.data = {"deck": [], "hero_class": "", "pending": None, "hero_pending": False}
            self.save()
            message = "已记录通票入场请求，等待新轮次回执" if self.goal_active else "使用一张现有通票进入普通竞技场"
            e.emit("log", message=message, entries=self.entries,
                   entry_limit=entry_limit, tickets_before=tickets_before)
            self.click(ticket, 3)
            return True
        if scene.kind in ("arena_heroes", "arena_draft"):
            self.entry_pending = False
            self.draft_tick(scene)
            return True
        if scene.kind == "arena_ready":
            self.commit_pending("READY")
            if not self.goal_active and e.stats["games"] >= e.config.max_games:
                e.status("已完成", f"已完成 {e.stats['games']} 局竞技场并返回备战页")
                e.stop_event.set()
                return True
            button = scene.find("开始", "对战", x_min=.62, y_min=.65)
            if not button:
                raise RuntimeError("竞技场备战页未识别到开始按钮")
            try:
                e.driver.click(button)
            except (CursorNotSettled, PointOccluded) as error:
                # Both exceptions precede button-down in driver.click.
                # The next tick must read the live page and locate Start again.
                self.start_input_failures += 1
                if self.start_input_failures >= 3:
                    detail = str(error)
                    if scene.find("网易炉石传说盒子", "切换外置"):
                        detail += "。画面有盒子内置面板，可用面板上的「切换外置」重新测试"
                    elif isinstance(error, PointOccluded):
                        detail += "。移开遮挡「开始」按钮的窗口后可重新启动"
                    raise RuntimeError(f"三次尝试均未点击竞技场「开始」。{detail}") from error
                e.status("等待鼠标", f"「开始」尚未点击，已重试 {self.start_input_failures}/3。{error}。F8 停止")
                e.pause(2)
                return True
            self.start_input_failures = 0
            e.awaiting_match = True
            e.status("匹配中", "已点击开始，等待游戏进入匹配")
            e.pause(3)
            e.last_progress = time.monotonic()
            return True
        return False

    def clear_rewards(self):
        if self.reward_opened or self.reward_targets or self.reward_revealed:
            self.reward_opened = False
            self.reward_targets = []
            self.reward_revealed = []
            self.save()

    @staticmethod
    def safe_reward_point(point):
        return (isinstance(point, (tuple, list)) and len(point) == 2
                and all(isinstance(value, (int, float)) and np.isfinite(value) for value in point)
                and .18 < point[0] < .82 and .28 < point[1] < .60)

    @staticmethod
    def reward_tokens(frame):
        """Locate the large cyan reward tokens on the completed Arena panel."""
        if frame is None:
            return []
        import cv2
        pixels = np.asarray(frame.convert("RGB"))
        h, w = pixels.shape[:2]
        r, g, b = (pixels[:, :, i].astype(float) for i in range(3))
        mask = ((g > 150) & (b > 140) & (g-r > 65) & (b-r > 65)).astype("uint8") * 255
        mask[:int(h*.28)] = 0
        mask[int(h*.78):] = 0
        mask[:, :int(w*.18)] = 0
        mask[:, int(w*.82):] = 0
        mask = cv2.dilate(mask, np.ones((max(3, int(h*.018)), max(3, int(w*.012))), np.uint8))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        points = []
        for contour in contours:
            x, y, cw, ch = cv2.boundingRect(contour)
            center = ((x+cw/2)/w, (y+ch/2)/h)
            if (ArenaController.safe_reward_point(center) and .07 < cw/w < .30 and .10 < ch/h < .45
                    and cv2.contourArea(contour)/(w*h) > .012):
                points.append(center)
        return sorted(points) if len(points) <= 5 else []

    def commit_pending(self, fingerprint):
        pending = self.data.get("pending")
        if pending and pending["fingerprint"] != fingerprint:
            self.data["deck"].extend(pending["cards"])
            self.data["pending"] = None
            self.resuming_pick = self.pick_retried = False
            self.save()
            self.engine.emit("log", message="已确认选牌界面更新", picked=pending["cards"], deck_size=len(self.data["deck"]))

    @staticmethod
    def hero_choices(scene):
        found = sorted([(box, CLASS_NAMES[box.text]) for box in scene.boxes
                        if box.text in CLASS_NAMES and .2 < box.x < .65 and .3 < box.y < .6 and box.score > .7],
                       key=lambda item: item[0].x)
        if (len(found) != 3 or len({cls for _, cls in found}) != 3
                or any(abs(box.x - x) > .055 for (box, _), x in zip(found, (.28, .42, .56)))
                or max(box.y for box, _ in found) - min(box.y for box, _ in found) > .035):
            return []
        return found

    def recover_hero_choices(self, scene):
        """Re-read one observed class-label line; never infer a missing class."""
        if scene.kind != "arena_heroes" or self.hero_choices(scene):
            return scene
        e = self.engine
        reader = getattr(e.vision, "read_card_title", None)
        frame = getattr(e, "last_frame", None)
        if not callable(reader) or frame is None:
            return scene
        known = [box for box in scene.boxes if box.text in CLASS_NAMES and box.score > .7
                 and .2 < box.x < .65 and .3 < box.y < .6]
        if not known or max(box.y for box in known) - min(box.y for box in known) > .035:
            return scene
        row_y = sum(box.y for box in known) / len(known)
        labels = []
        for x in (.28, .42, .56):
            matches = [box for box in scene.boxes if abs(box.x - x) <= .055
                       and abs(box.y - row_y) <= .025 and box.score >= .65 and 2 <= len(box.text) <= 6]
            if len(matches) != 1:
                return scene
            labels.append(matches[0])
        replacements = {}
        for label in labels:
            if label.text in CLASS_NAMES and label.score > .7:
                continue
            # Use the detected text extent, not a fixed four-character window:
            # a few clipped pixels can make color and gray reads disagree.
            # Bounded padding keeps the crop on this class-label line, away
            # from the portrait name below. read_card_title still requires two
            # independent exact readings at >= .85; no fuzzy class aliasing.
            if not (.012 <= label.width <= .09 and .012 <= label.height <= .04):
                continue
            bounds = (label.x-label.width/2-.003, label.y-label.height/2-.003,
                      label.x+label.width/2+.003, label.y+label.height/2+.003)
            read = reader(frame, bounds)
            if len(read.boxes) != 1:
                continue
            candidate = read.boxes[0]
            if (candidate.text in CLASS_NAMES and candidate.score >= .85
                    and abs(candidate.x - label.x) <= .026 and abs(candidate.y - label.y) <= .015):
                replacements[id(label)] = candidate
        if not replacements:
            return scene
        corrected = Scene([replacements.get(id(box), box) for box in scene.boxes])
        return corrected if self.hero_choices(corrected) else scene

    @staticmethod
    def draft_count(scene):
        counts = {int(m[1]) for b in scene.boxes if b.x > .67 and b.score >= .85
                  and (m := re.fullmatch(r"(\d+)\s*/\s*30", b.text.strip()))}
        if len(counts) != 1:
            return None
        count = counts.pop()
        return count if count <= 30 else None

    def draft_tick(self, scene):
        # The exact visible layout is verified against the running client before
        # sending a pick. Unknown/ambiguous offers stop instead of choosing blind.
        e = self.engine
        if scene.kind == "arena_heroes":
            scene = self.recover_hero_choices(scene)
        count = self.draft_count(scene)
        pending = self.data.get("pending")
        if pending:
            expected = len(self.data["deck"])+len(pending["cards"])
            if count == expected:
                self.commit_pending("confirmed-count:"+str(count))
                return
            if count is not None and count != len(self.data["deck"]):
                raise RuntimeError(f"选牌数量与预期不符：预期 {expected}，界面 {count}")
            expired = time.monotonic() - self.waiting_at >= 15
            if (count is not None and scene.kind == "arena_draft" and len(pending["cards"]) == 1
                    and not self.pick_retried and (self.resuming_pick or expired)
                    and not scene.find("传说团队", "传说组合", y_max=.25)):
                self.retry_single_pick(scene, pending, count)
            elif expired:
                raise RuntimeError("未确认选牌数量更新，已保留当前选牌进度")
            else:
                e.pause(.5)
            return
        if scene.kind == "arena_heroes":
            classes = self.hero_choices(scene)
            if len(classes) != 3:
                e.read_scene(save=True)
                raise RuntimeError("竞技场职业选择尚未识别出完整三个英雄，已保存画面")
            selected, reason = self.advisor.choose_class([cls for _, cls in classes])
            box = next(box for box, cls in classes if cls == selected)
            self.data["hero_class"] = selected
            self.data["hero_pending"] = True
            self.save()
            e.status("竞技场选职业", box.text)
            e.emit("log", message="选择竞技场职业", hero_class=selected, reason=reason)
            self.click((box.x, box.y-.12), 2)
            return
        if scene.find("传说团队", "传说组合", y_max=.25):
            self.package_tick(scene)
            return
        offers, points = self.single_offers(scene)
        fingerprint = json.dumps([offers, f"{count}/30" if count is not None else ""], sort_keys=True)
        ranked = self.advisor.rank(offers, self.data["deck"], self.data["hero_class"])
        if any(score.unknown_ids for score in ranked):
            raise RuntimeError("竞技场候选包含未识别卡牌，停止以防漏评")
        best = ranked[0]
        index = best.index if hasattr(best, "index") else best["index"]
        self.data["pending"] = {"fingerprint": fingerprint, "cards": offers[index]}
        self.resuming_pick = self.pick_retried = False
        self.save()
        self.waiting_at = time.monotonic()
        e.status("竞技场选牌", "评估曲线、解牌和配合，选择第 "+str(index+1)+" 项")
        e.emit("log", message="竞技场选牌决策", offers=offers, selected=index, scores=[str(x) for x in ranked], deck_size=len(self.data["deck"]))
        self.click(points[index], 1.8)

    def retry_single_pick(self, scene, pending, count):
        e = self.engine
        try:
            saved = json.loads(pending.get("fingerprint", ""))
        except (TypeError, ValueError):
            saved = None
        if (not isinstance(saved, list) or len(saved) != 2
                or not isinstance(saved[1], str) or re.sub(r"\s+", "", saved[1]) != f"{count}/30"):
            raise RuntimeError("待确认选牌缺少对应张数，已保留进度")
        for frame in range(2):
            if frame:
                e.pause(.5)
                scene = e.read_scene()
                if scene.kind != "arena_draft" or self.draft_count(scene) != count:
                    return  # Reconcile the new scene in the main loop.
                if scene.find("传说团队", "传说组合", y_max=.25):
                    return
            offers, points = self.single_offers(scene)
            if offers != saved[0] or offers.count(pending["cards"]) != 1:
                raise RuntimeError("当前三个候选与待确认选牌记录不一致，已保留进度")
        index = offers.index(pending["cards"])
        self.resuming_pick = False
        self.pick_retried = True
        self.waiting_at = time.monotonic()
        e.status("竞技场续选", f"已核对 {count}/30 和三个候选，补选第 {index+1} 张")
        e.emit("log", message="复核后补选上次未确认的卡牌", deck_size=count, cards=pending["cards"])
        self.click(points[index], 1.8)

    def single_offers(self, scene):
        e = self.engine
        matches = []
        for box in scene.boxes:
            if box.score < .65 or not (.16 < box.x < .67 and .16 < box.y < .82):
                continue
            card = self.resolver.resolve(box.text)
            if card:
                matches.append((box, card))
        cards = [(box, card) for box, card in matches if card.get("type") != "HERO" and .30 < box.y < .41]
        # Single-card drafting commits on the first click, unlike the legendary
        # preview. Resolve every option before clicking any card.
        columns = []
        for x in (.282, .416, .552):
            found = [(box, card) for box, card in cards if abs(box.x-x) < .06]
            if len(found) != 1:
                if hasattr(e, "last_frame"):
                    enlarged = e.vision.read_region(e.last_frame, (x-.065, .32, x+.065, .415))
                    found = [(box, self.resolver.resolve(box.text)) for box in enlarged.boxes]
                    found = [(box, card) for box, card in found if card]
            if len(found) != 1 and hasattr(e, "last_frame") and hasattr(e.vision, "read_card_title"):
                for half_width in (.05, .06):
                    title = e.vision.read_card_title(e.last_frame, (x-half_width, .356, x+half_width, .390))
                    direct = [(box, self.resolver.resolve(box.text)) for box in title.boxes]
                    direct = [(box, card) for box, card in direct if card]
                    if len(direct) == 1:
                        found = direct
                        e.emit("log", message="直接核对金色或复杂饰框卡名", name=found[0][1]["name"])
                        break
            if len(found) != 1 and hasattr(e, "last_frame"):
                detail = e.vision.read_region(e.last_frame, (x-.075, .28, x+.075, .53), scale=2)
                titles = [b for b in detail.boxes if .32 < b.y < .405 and len(b.text) >= 2]
                rules = "".join(b.text for b in sorted(detail.boxes, key=lambda b: b.y) if .405 < b.y < .49)
                contextual = [(b, self.resolver.resolve_rules(b.text, rules)
                               or self.resolver.resolve_keyword_rules(b.text, rules)) for b in titles]
                contextual = [(b, card) for b, card in contextual if card]
                if len(contextual) == 1:
                    found = contextual
                    e.emit("log", message="结合卡名与可见效果核对竞技场卡牌", name=found[0][1]["name"])
                elif hasattr(e.vision, "read_card_stats"):
                    stats = e.vision.read_card_stats(e.last_frame, x)
                    combined = [(b, self.resolver.resolve_printed_stats(b.text, rules, stats)) for b in titles]
                    combined = [(b, card) for b, card in combined if card]
                    if len(combined) == 1:
                        found = combined
                        e.emit("log", message="结合卡名、完整效果与三项数值核对竞技场卡牌",
                               name=found[0][1]["name"], printed_stats=stats)
                if len(found) != 1:
                    found = self.draft_title_with_stats(scene, x, rules)
                badge_reader = getattr(e.vision, "read_draft_badge_detail", None)
                if len(found) != 1 and len(titles) == 1 and rules and callable(badge_reader):
                    stats = badge_reader(e.last_frame, x)
                    card = self.resolver.resolve_printed_stats(titles[0].text, rules, stats)
                    if card:
                        found = [(titles[0], card)]
                        e.emit("log", message="复核数值框、完整效果与卡名", name=card["name"], printed_stats=stats)
            if len(found) != 1:
                found = self.signature_draft_title(scene, x)
            if len(found) == 1:
                columns.extend(found)
        cards = columns
        if len(cards) < 3:
            e.read_scene(save=True)
            raise RuntimeError("竞技场选牌未能识别完整候选卡牌，已停止以防错选")
        # Three columns are inferred from the observed card title positions.
        centers = sorted({round(box.x, 2) for box, _ in cards})
        groups = []
        for x in centers:
            if not groups or x-groups[-1][-1] > .07:
                groups.append([x])
            else:
                groups[-1].append(x)
        if len(groups) != 3:
            raise RuntimeError("竞技场候选卡牌列数不明确，暂不发送选择")
        xs = [sum(g)/len(g) for g in groups]
        offers, points = [[], [], []], [None, None, None]
        for box, card in cards:
            i = min(range(3), key=lambda k: abs(xs[k]-box.x))
            offers[i].append(card["id"])
            if points[i] is None or box.y < points[i][1]:
                points[i] = (box.x, box.y)
        if not all(offers):
            raise RuntimeError("竞技场三个候选组合不完整")
        return offers, points

    def signature_draft_title(self, scene, x):
        """Recover one isolated lower title only with exact name and all badges."""
        e = self.engine
        title_reader = getattr(e.vision, "read_card_title", None)
        stats_reader = getattr(e.vision, "read_signature_card_stats", None)
        if (not callable(title_reader) or not callable(stats_reader)
                or getattr(e, "last_frame", None) is None or scene.kind != "arena_draft"):
            return []
        headings = {normalized(s) for s in ("为你的套牌选择一张牌", "选择一张卡牌", "选择卡牌")}
        if not any(normalized(b.text) in headings and b.score >= .9 and .2 < b.x < .65 and b.y < .22
                   for b in scene.boxes):
            return []
        # Full-art cards have one isolated lower title instead of rules lines.
        # The drafted-card list lies outside these three columns; tribe labels
        # lie below this title band. Never accept a name within a rules block.
        body = [b for b in scene.boxes if abs(b.x-x) < .055 and .405 < b.y < .49
                and b.score >= .65 and len(normalized(b.text)) >= 2]
        if len(body) != 1:
            return []
        label = body[0]
        if (not .44 < label.y < .485 or label.score < .85
                or not .015 <= label.width <= .11 or not .012 <= label.height <= .045):
            return []
        card = self.resolver.names.get(normalized(label.text))
        if not card or not card.get("collectible") or card.get("type") != "MINION":
            return []
        bounds = (label.x-label.width/2-.003, label.y-label.height/2-.003,
                  label.x+label.width/2+.003, label.y+label.height/2+.003)
        read = title_reader(e.last_frame, bounds)
        if (len(read.boxes) != 1 or read.boxes[0].score < .85
                or normalized(read.boxes[0].text) != normalized(card["name"])):
            return []
        stats = stats_reader(e.last_frame, x)
        if (not isinstance(stats, dict) or set(stats) != {"cost", "attack", "health"}
                or any(type(stats[k]) is not int or card.get(k) != stats[k] for k in stats)):
            return []
        e.emit("log", message="核对异画底部完整卡名与三项印刷数值", name=card["name"], printed_stats=stats)
        return [(label, card)]

    def draft_title_with_stats(self, scene, x, rules):
        """Use native title pixels only together with complete rules and stats."""
        e = self.engine
        reader = getattr(e.vision, "read_draft_title_detail", None)
        stats_reader = getattr(e.vision, "read_card_stats_consensus", None)
        if (not callable(reader) or not callable(stats_reader) or not rules
                or getattr(e, "last_frame", None) is None or scene.kind != "arena_draft"):
            return []
        headings = {normalized(s) for s in ("为你的套牌选择一张牌", "选择一张卡牌", "选择卡牌")}
        if not any(normalized(b.text) in headings and b.score >= .9 and .2 < b.x < .65 and b.y < .22
                   for b in scene.boxes):
            return []
        anchors = [b for b in scene.boxes if abs(b.x-x) < .055 and .32 < b.y < .405
                   and b.score >= .65 and len(normalized(b.text)) >= 3]
        if len(anchors) != 1:
            return []
        native = reader(e.last_frame, anchors[0])
        if len(native.boxes) != 1 or native.boxes[0].score < .80:
            return []
        stats = stats_reader(e.last_frame, x)
        title = native.boxes[0]
        card = self.resolver.resolve_printed_stats(title.text, rules, stats)
        if not card:
            return []
        e.emit("log", message="原生双色标题与完整效果、三项数值联合核对竞技场卡牌",
               name=card["name"], printed_stats=stats)
        return [(title, card)]

    def preview_choices(self):
        mirror = getattr(self.engine, "mumu_logs", None)
        session = (mirror.sync() if mirror is not None else latest_session(self.engine.config.install_dir))
        path = session / "Arena.log" if session else None
        if not path or not path.exists():
            return []
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size-65536))
            text = stream.read().decode("utf-8", errors="replace")
        return re.findall(r"Client chooses: .*?\(([A-Za-z0-9_]+)\)", text)

    def package_tick(self, scene):
        e = self.engine
        offers = []
        excluded = []
        points = [(.282, .32), (.416, .32), (.552, .32)]
        for i, point in enumerate(points):
            before = self.preview_choices()
            self.click(point, .8)
            preview = e.read_scene(save=True)
            after = self.preview_choices()
            if len(after) <= len(before) or not e.cards.get(after[-1]):
                raise RuntimeError("传说组合预览缺少新的卡牌识别回执")
            main = after[-1]
            # Fabled packages can have two support cards in the current client.
            # Count visible mana gems so a missing OCR row cannot silently turn
            # a four-card package into a misleading three-card score.
            frame = e.last_frame
            pixels = np.asarray(frame)
            w, h = frame.size
            slots = []
            for y in (.303, .349, .396):
                crop = pixels[int((y-.015)*h):int((y+.015)*h), int(.432*w):int(.444*w), :3].astype(float)
                if crop.size and np.mean((crop[:,:,2] > 100) & (crop[:,:,2] > crop[:,:,0]*1.15)) > .06:
                    slots.append(y)
            rows = sorted([b for b in preview.boxes if .45 < b.x < .60 and .28 < b.y < .47 and len(b.text) >= 3], key=lambda b: b.y)
            cards = []
            unrecognized = []
            for y in slots:
                candidates = [row for row in rows if abs(row.y-y) < .022]
                recognized = [self.resolver.resolve(re.sub(r"^\d+\s*", "", row.text)) for row in candidates]
                recognized = [card for card in recognized if card]
                if len(recognized) != 1:
                    detail = e.vision.read_region(frame, (.45, y-.025, .60, y+.025), scale=3)
                    recognized = [self.resolver.resolve(re.sub(r"^\d+\s*", "", row.text)) for row in detail.boxes]
                    recognized = [card for card in recognized if card]
                if len(recognized) == 1:
                    cards.append(recognized[0]["id"])
                else:
                    unrecognized.append((y, candidates))
            if len(slots) not in (2, 3) or len(cards) != len(slots) or not preview.find("包含卡牌"):
                if len(slots) in (2, 3) and len(unrecognized) == 1:
                    y, candidates = unrecognized[0]
                    recovered = self.diagnose_package_row(preview, frame, y, candidates, main, i)
                    if isinstance(recovered, dict):
                        cards.insert(slots.index(y), recovered["id"])
            if len(slots) not in (2, 3) or len(cards) != len(slots) or not preview.find("包含卡牌"):
                reason = "配套卡牌识别不完整，未参与评分"
                excluded.append({"index": i, "main": main, "reason": reason})
                # Preserve the original three-slot indexing. An unknown
                # package is never scored as empty or used as pending cards.
                offers.append(None)
                e.emit("log", message=reason, index=i, main=main, labels=[b.text for b in rows])
            else:
                offers.append([main, *cards])
                e.emit("log", message="已读取完整传说组合", index=i, cards=offers[-1],
                       names=[e.cards.get(cid).get("name", cid) for cid in offers[-1]])
            # Clicking this empty part of the draft board dismisses the preview
            # without committing it; Escape opens the game menu instead.
            self.click((.645, .54), .5)
            returned = e.read_scene()
            if not returned.find("传说团队", "传说组合", y_max=.25):
                raise RuntimeError("组合预览未回到三选一界面")
        available = [index for index, offer in enumerate(offers) if offer is not None]
        if len(available) < 2:
            raise RuntimeError("至少两组传说组合必须完整识别全部可见配套卡牌后才能选择")
        ranked = self.advisor.rank([offers[index] for index in available], self.data["deck"], self.data["hero_class"])
        if any(score.unknown_ids for score in ranked):
            raise RuntimeError("传说组合认牌不完整")
        best = ranked[0]
        selected = available[best.index]
        self.data["pending"] = {"fingerprint": json.dumps(offers), "cards": offers[selected]}
        self.save()
        self.waiting_at = time.monotonic()
        e.emit("log", message="比较三组完整传说组合" if not excluded else "排除未识别组合，仅比较两组完整传说组合",
               selected=selected, evaluated_indices=available, excluded=excluded,
               offers=offers, scores=[{"index": available[s.index], "score": s.score, "reasons": s.reasons} for s in ranked])
        e.status("竞技场选牌", "选择整体评分最高的完整传说组合")
        self.click(points[selected], 1)

    def diagnose_package_row(self, preview, frame, slot_y, candidates, main, package_index):
        """Collect one hover and independently verify it; never click a card."""
        e = self.engine
        headings = [b for b in preview.boxes if normalized(b.text) == "包含卡牌"
                    and b.score >= .9 and .45 < b.x < .6 and .20 < b.y < .27]
        if len(headings) != 1 or len(candidates) != 1:
            return False
        row = candidates[0]
        if (not .45 < row.x < .6 or not .28 < row.y < .43 or abs(row.y-slot_y) >= .022
                or row.score < .65 or not .025 <= row.width <= .15
                or not .015 <= row.height <= .05 or not 3 <= len(normalized(row.text)) <= 18):
            return False
        costs = [b for b in preview.boxes if .425 < b.x < .45 and abs(b.y-row.y) < .015
                 and b.score >= .9 and re.fullmatch(r"\d{1,2}", b.text.strip())]
        if len(costs) != 1:
            return False
        session_file = getattr(e, "session_file", None)
        before_name = after_name = None
        if session_file:
            prefix = f"{session_file.stem}-package-{package_index}-row-{round(slot_y*1000)}"
            before = session_file.with_name(prefix+"-before.png")
            frame.save(before)
            before_name = before.name
        mobile = getattr(getattr(e, "config", None), "backend", "windows") == "mumu"
        if mobile:
            hovered = e.touch_preview_scene((row.x, row.y), delay=.8, save=True)
        else:
            e.driver.move((row.x, row.y))
            e.pause(.8)
            hovered = e.read_scene(save=True)
        if session_file:
            after = session_file.with_name(prefix+"-hover.png")
            e.last_frame.save(after)
            after_name = after.name
        e.emit("log", message="未识别配套行已悬停采集，待完整独立核验", main=main, package_index=package_index,
               row_point=[row.x, row.y], row_label=row.text, row_cost=int(costs[0].text),
               before_screenshot=before_name, hover_screenshot=after_name,
               hover_labels=[{"text": b.text, "score": round(b.score, 4), "x": round(b.x, 5),
                              "y": round(b.y, 5), "width": round(b.width, 5), "height": round(b.height, 5)}
                             for b in hovered.boxes])
        for attempt in range(3):
            recovered = self.recover_package_hover(preview, frame, hovered, e.last_frame, row, slot_y,
                                                   int(costs[0].text), main)
            if recovered:
                return recovered
            if attempt == 2:
                break
            # Keep the already bound pointer position. Every new frame must
            # independently satisfy all checks against the original before
            # frame. Capture/input/authorization/F8 errors are not caught.
            if mobile:
                hovered = e.touch_preview_scene((row.x, row.y), delay=.8, save=True)
            else:
                e.pause(.35)
                hovered = e.read_scene(save=True)
            if session_file:
                retry = session_file.with_name(prefix+f"-hover-retry{attempt+1}.png")
                e.last_frame.save(retry)
            e.emit("log", message="同一配套悬停位置重新采集完整证据", main=main,
                   package_index=package_index, attempt=attempt+2,
                   screenshot=retry.name if session_file else None)
        return True

    @staticmethod
    def package_title_matches(name, observed, alphabet):
        """Only model-absent characters may be substituted/omitted in this path."""
        name, observed = normalized(name), normalized(observed)
        supported = {normalized(c) for c in alphabet}
        unknown = [c not in supported for c in name]
        if not 1 <= sum(unknown) <= 2 or len(name)-sum(unknown) < 3:
            return False
        pattern, i = [], 0
        while i < len(name):
            if not unknown[i]:
                pattern.append(re.escape(name[i])); i += 1
                continue
            end = i+1
            while end < len(name) and unknown[end]:
                end += 1
            pattern.append(".{0,"+str(end-i)+"}")
            i = end
        return bool(re.fullmatch("".join(pattern), observed))

    def recover_package_hover(self, before_scene, before, scene, frame, row, slot_y, row_cost, main):
        """Fuse fresh tooltip, complete rules, badges and supported title glyphs."""
        e = self.engine
        def reject(reason, **details):
            e.emit("log", message="配套悬浮牌未通过核验", reason=reason, main=main,
                   row_y=slot_y, **details)
            return None
        if not all(callable(getattr(e.vision, name, None)) for name in
                   ("recognition_characters", "read_package_hover_stats", "package_hover_changed")):
            return reject("缺少独立悬浮牌读取能力")
        if not e.vision.package_hover_changed(before, frame, slot_y):
            return reject("原配套行高亮或右侧新弹牌证据不符")
        # Reject a pre-existing tooltip, and never use the left legendary card.
        if any(.62 < b.x < .84 and .38 < b.y < .63 and b.score >= .65 for b in before_scene.boxes):
            return reject("悬停前右侧已有弹牌，无法绑定新内容")
        alphabet = e.vision.recognition_characters()
        if not alphabet:
            return reject("无法取得实际识别模型字表")
        clean = lambda s: re.sub(r"[^\w+/-]", "", plain_text(s)).lower()
        def evidence(view, variant):
            titles = [b for b in view.boxes if .65 < b.x < .78 and .39 < b.y < .47
                      and .035 <= b.height <= .09 and .04 <= b.width <= .18 and b.score >= .65]
            if len(titles) != 1:
                return reject("右侧标题检测框数量或几何不符", variant=variant, title_count=len(titles))
            title = titles[0]
            bodies = sorted([b for b in view.boxes if .62 < b.x < .84 and title.y+.07 < b.y < title.y+.20], key=lambda b: b.y)
            if (not 1 <= len(bodies) <= 4 or any(b.score < .90 or abs(b.x-title.x) > .055
                    or not .018 <= b.height <= .06 for b in bodies)):
                return reject("右侧完整规则行置信度或几何不符", variant=variant)
            rows = [b for b in view.boxes if .45 < b.x < .60 and abs(b.y-slot_y) < .022 and len(normalized(b.text)) >= 3]
            costs = [b for b in view.boxes if .425 < b.x < .45 and abs(b.y-slot_y) < .015
                     and b.score >= .90 and re.fullmatch(r"\d{1,2}", b.text.strip())]
            if (len(rows) != 1 or rows[0].score < .65 or len(costs) != 1 or int(costs[0].text) != row_cost
                    or not view.find("包含卡牌", exact=True, x_min=.45, x_max=.60, y_min=.20, y_max=.27)):
                return reject("配套行、费用或预览标题不符", variant=variant)
            return title, clean("".join(b.text for b in bodies)), rows[0].text
        first = evidence(scene, "color")
        if not first:
            return None
        second = evidence(e.vision.read(frame.convert("L").convert("RGB")), "gray")
        if not second:
            return None
        if first[1] != second[1]:
            return reject("彩色与灰度完整规则不一致")
        if abs(first[0].x-second[0].x) > .01 or abs(first[0].y-second[0].y) > .01:
            return reject("彩色与灰度标题位置不一致")
        title = first[0]
        if min(title.score, second[0].score) < .90 or normalized(title.text) != normalized(second[0].text):
            # Both observations locate one ribbon. Re-read the SAME native
            # crop in color and grayscale; never mix a fresh local reading
            # with the other view's full-frame OCR evidence.
            left = min(b.x-b.width/2 for b in (title, second[0]))
            right = max(b.x+b.width/2 for b in (title, second[0]))
            top = min(b.y-b.height/2 for b in (title, second[0]))
            bottom = max(b.y+b.height/2 for b in (title, second[0]))
            anchor = TextBox(title.text, min(title.score, second[0].score),
                             (left+right)/2, (top+bottom)/2, right-left, bottom-top)
            reader = getattr(e.vision, "read_package_hover_title_detail", None)
            detail = reader(frame, anchor) if callable(reader) else Scene([])
            if len(detail.boxes) != 1 or detail.boxes[0].score < .90:
                return reject("同一原生标题框的双色复读未达成高置信一致", color_title=title.text,
                              gray_title=second[0].text, color_score=title.score, gray_score=second[0].score)
            title = detail.boxes[0]
        stats = e.vision.read_package_hover_stats(frame, title)
        if (not isinstance(stats, dict) or set(stats) != {"cost", "attack", "health"}
                or any(type(value) is not int for value in stats.values()) or stats["cost"] != row_cost):
            return reject("独立双色三数值或原行费用不符", printed_stats=stats)
        candidates = [card for card in e.cards.by_id.values() if card.get("collectible")
                      and card.get("type") == "MINION" and card["id"] != main
                      and all(card.get(key) == value for key, value in stats.items())
                      and clean(card.get("text", "")) == first[1]
                      and all(self.package_title_matches(card.get("name", ""), text, alphabet)
                              for text in (row.text, title.text, first[2], second[2]))]
        if len(candidates) != 1:
            return reject("完整规则、三数值及模型已知标题字符未唯一匹配", candidate_count=len(candidates),
                          title=title.text, printed_stats=stats)
        card = candidates[0]
        e.emit("log", message="新配套悬浮牌的完整规则、三数值与已知标题字符一致", card_id=card["id"],
               name=card["name"], printed_stats=stats, row_point=[row.x, row.y],
               model_missing_characters=[c for c in normalized(card["name"]) if c not in alphabet])
        return card
