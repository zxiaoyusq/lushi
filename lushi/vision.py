from __future__ import annotations
from dataclasses import dataclass
import re
import numpy as np


def normalized(text):
    return re.sub(r"[\s·。.:：'’\-]", "", text).lower()


@dataclass
class TextBox:
    text: str
    score: float
    x: float
    y: float
    width: float = 0
    height: float = 0


class Scene:
    def __init__(self, boxes):
        self.boxes = boxes

    def find(self, *words, y_min=0, y_max=1, x_min=0, x_max=1, exact=False):
        for b in self.boxes:
            text = normalized(b.text)
            if b.score < .55 or not (y_min <= b.y <= y_max and x_min <= b.x <= x_max):
                continue
            if any(text == normalized(word) if exact else normalized(word) in text for word in words):
                return (b.x, b.y)
        return None

    @property
    def text(self): return " | ".join(b.text for b in self.boxes)

    @property
    def mumu_offline_notice(self):
        return bool(self.find("当前处于离线状态", exact=True) or
                    self.find("重新连接才能继续游戏", "离线浏览你的收藏") or
                    self.find("重新连接", exact=True, x_min=.35, x_max=.65, y_min=.15, y_max=.36) or
                    self.find("重新连接", exact=True, x_min=.30, x_max=.49, y_min=.68, y_max=.84))

    def mumu_reconnect_control(self):
        # The title and the left button have identical text on the CN Android client.
        def unique(word, left, right, top, bottom):
            boxes = [b for b in self.boxes if normalized(b.text) == word and b.score >= .86
                     and left <= b.x <= right and top <= b.y <= bottom]
            return boxes[0] if len(boxes) == 1 else None

        title = unique("重新连接", .42, .58, .16, .33)
        headline = unique("当前处于离线状态", .39, .61, .46, .59)
        reconnect = unique("重新连接", .32, .49, .69, .83)
        cancel = unique("取消", .51, .68, .69, .83)
        if not all((title, headline, reconnect, cancel)) or abs(reconnect.y - cancel.y) > .025:
            return None
        body = sorted((b for b in self.boxes if b.score >= .80 and .27 <= b.x <= .73
                       and headline.y + .015 <= b.y <= reconnect.y - .045), key=lambda b: (b.y, b.x))
        wording = "".join(re.findall(r"[\u4e00-\u9fff]+", "".join(b.text for b in body)))
        if wording == "你需要重新连接才能继续游戏不过你仍可以离线浏览你的收藏":
            return reconnect.x, reconnect.y
        return None

    def mumu_result_control(self, result):
        if self.kind != "result":
            return None
        words = {"点击继续", "点击任意位置", "点击任意位置继续", "点击屏幕任意位置继续"}
        buttons = [b for b in self.boxes if normalized(b.text) in words and b.score >= .85
                   and .22 <= b.x <= .78 and .35 <= b.y <= .94]
        if len(buttons) == 1:
            return buttons[0].x, buttons[0].y
        titles = {"WON": {"胜利"}, "LOST": {"战败", "失败"}, "CONCEDED": {"战败", "失败"}}.get(result, set())
        banners = [b for b in self.boxes if b.text.strip(" ！!") in titles and b.score >= .86
                   and .33 <= b.x <= .67 and .18 <= b.y <= .73]
        if not buttons and len(banners) == 1:
            return banners[0].x, banners[0].y
        return None

    def mumu_startup_control(self):
        """Controls confirmed on the MuMu CN client, including overlays above the landing screen."""
        def button(word, left, right, top, bottom):
            boxes = [b for b in self.boxes if b.score >= .85 and normalized(b.text) == word
                     and left < b.x < right and top < b.y < bottom]
            return (boxes[0].x, boxes[0].y) if len(boxes) == 1 else None

        if self.find("加速服务", "立即加速"):
            skip = button("不加速", .23, .50, .48, .75)
            if skip and self.find("立即加速", x_min=.5) and self.find("MuMu", "加速服务", y_max=.55):
                return "不加速", skip
            return None
        if self.find("通行证") and self.find("在商店", x_min=.57):
            close = button("关闭", .40, .60, .63, .83)
            if close:
                return "关闭通行证介绍", close
            return None
        if self.kind == "landing" and self.find("抵制不良游戏", "注意自我保护"):
            start = button("点击开始", .36, .64, .67, .9)
            if start:
                return "点击开始", start
        return None

    @property
    def card_ban_close(self):
        titles = [b for b in self.boxes if normalized(b.text) == "卡牌禁用提示"
                  and .43 <= b.x <= .57 and .54 <= b.y <= .62]
        bodies = [b for b in self.boxes if normalized(b.text) == "这张牌已在竞技模式中被禁用"
                  and .40 <= b.x <= .60 and .60 <= b.y <= .68]
        if (len(titles) != 1 or len(bodies) != 1 or min(titles[0].score, bodies[0].score) < .9
                or titles[0].y >= bodies[0].y):
            return None
        controls = [b for b in self.boxes if b.score >= .55 and .28 <= b.x <= .72 and .68 <= b.y <= .77]
        if len(controls) == 1:
            close = controls[0]
            if normalized(close.text) == "关闭" and close.score >= .9 and .46 <= close.x <= .54:
                return close.x, close.y
        return None

    @property
    def card_update_confirm(self):
        titles = [b for b in self.boxes if normalized(b.text) == "以下卡牌有所变动"
                  and b.score >= .9 and .41 <= b.x <= .59 and .17 <= b.y <= .34]
        controls = [b for b in self.boxes if b.score >= .55 and .25 <= b.x <= .75 and .76 <= b.y <= .87]
        if len(titles) == 1 and len(controls) == 1:
            ok = controls[0]
            if normalized(ok.text) == "确定" and ok.score >= .9 and abs(ok.x - titles[0].x) <= .04:
                return ok.x, ok.y
        return None

    @property
    def weekly_notice_title(self):
        return any(normalized(b.text) == "你的每周任务" and b.score >= .90
                   and .42 <= b.x <= .58 and .15 <= b.y <= .30 for b in self.boxes)

    @property
    def weekly_notice_dismiss(self):
        """Only the observed three-card weekly notification grants this click."""
        if not self.weekly_notice_title:
            return None
        for left, right in ((.28, .39), (.44, .56), (.61, .72)):
            rewards = [b for b in self.boxes if b.score >= .85 and left <= b.x <= right
                       and .32 <= b.y <= .42 and re.fullmatch(r"[1-9][0-9]{2,4}", b.text.strip())]
            progress = [b for b in self.boxes if b.score >= .85 and left <= b.x <= right
                        and .60 <= b.y <= .70 and re.fullmatch(r"[0-9]+\s*/\s*[1-9][0-9]*", b.text.strip())]
            body = [b for b in self.boxes if b.score >= .85 and left <= b.x <= right
                    and .49 <= b.y < .60 and re.search(r"[\u4e00-\u9fff]", b.text)]
            if (len(rewards) != 1 or len(progress) != 1 or not body
                    or abs(rewards[0].x-progress[0].x) > .035):
                return None
        # Below all three cards, away from the tasks and any labelled control.
        if any(b.score >= .55 and .43 <= b.x <= .57 and .78 <= b.y <= .90 for b in self.boxes):
            return None
        return (.5, .84)

    @property
    def hub_buttons(self):
        buttons = [[b for b in self.boxes if b.score >= .85 and normalized(b.text) == name
                    and .35 <= b.x <= .65 and .23 <= b.y <= .60]
                   for name in ("传统对战", "酒馆战棋")]
        return (all(len(items) == 1 for items in buttons)
                and abs(buttons[0][0].x-buttons[1][0].x) <= .05
                and .035 <= buttons[1][0].y-buttons[0][0].y <= .15)

    @property
    def kind(self):
        if self.find("MuMu", "加速服务") and self.find("加速", "不加速"): return "mumu_acceleration"
        if self.find("通行证") and self.find("在商店", x_min=.57):
            return "battle_pass_offer"
        if self.find("断开连接", "连接已中断", "请重新登录", "游戏已关闭"): return "disconnected"
        # On the Chinese Mac login screen the timeout can overlap the startup notice.
        if self.find("超时", x_min=.25, x_max=.75) and self.find("启动炉石传说", x_min=.25, x_max=.75):
            return "disconnected"
        if self.find("发生错误", "等待几分钟") and self.find("确定", "确认"):
            return "match_error"
        if self.find("以下卡牌有所变动", exact=True, y_max=.36):
            return "card_update"
        if self.find("卡牌禁用提示", exact=True, y_min=.5, y_max=.65):
            return "card_ban"
        if self.weekly_notice_title:
            return "weekly_notice"
        if self.find("寻找对手", "搜寻对手", "正在匹配", "搜索对手", "旗鼓相当"):
            return "matching"
        if self.find("点击开始") or (self.find("抵制不良游戏") and self.find("注意自我保护")):
            return "landing"
        if self.find("本轮游戏完成", y_max=.35):
            return "arena_rewards"
        arena_title = self.find("竞技模式", "竞技场", exact=True, y_max=.15)
        arena_start = self.find("开始", "开始对战", "对战", exact=True, x_min=.62, y_min=.65)
        if arena_title and arena_start and self.find("查看套牌", exact=True, x_min=.2, x_max=.65, y_min=.75):
            return "arena_ready"
        if self.find("最佳奖励") and self.find("通票"):
            return "arena_entry"
        if self.find("做好准备", "当前奖励等级") and self.find("开始", x_min=.62, y_min=.65):
            return "arena_ready"
        if self.find("选择你的英雄", "选择英雄", "选择职业", y_max=.32):
            return "arena_heroes"
        if self.find("选择一张卡牌", "选择卡牌", "构建你的套牌", "组建你的套牌", "构筑套牌", y_max=.32):
            return "arena_draft"
        if self.find("竞技模式", "竞技场", y_max=.15) and self.find("开始", "对战", x_min=.62, y_min=.65):
            return "arena_ready"
        if self.find("选择模式", "选择对战模式"): return "mode_menu"
        if sum(bool(self.find(t, y_min=.2, y_max=.75)) for t in ("休闲模式", "标准模式", "狂野模式")) >= 2:
            return "mode_menu"
        if self.find("选择套牌", "选择卡组") and self.find("我的收藏", "开始"):
            return "decks"
        if self.hub_buttons: return "hub"
        if self.find("起始手牌", "替换手牌", "选择起始", "保留或替换"): return "mulligan"
        if self.find("胜利", "战败", "失败", "点击任意位置", "点击继续"): return "result"
        return "unknown"


class Vision:
    def __init__(self):
        from rapidocr_onnxruntime import RapidOCR
        self.ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)

    def read(self, image):
        # macOS screenshots may be RGBA. RapidOCR expects a three-channel OpenCV BGR array.
        if image.mode != "RGB":
            image = image.convert("RGB")
        # 1536-wide input retains small Chinese deck names while keeping CPU inference bounded.
        if image.width > 1536:
            image = image.resize((1536, round(image.height*1536/image.width)))
        pixels = np.array(image)[:, :, ::-1].copy()
        result, _ = self.ocr(pixels)
        boxes = []
        for quad, text, score in result or []:
            boxes.append(TextBox(text, float(score), float(sum(p[0] for p in quad)/4/image.width),
                                 float(sum(p[1] for p in quad)/4/image.height),
                                 float((max(p[0] for p in quad)-min(p[0] for p in quad))/image.width),
                                 float((max(p[1] for p in quad)-min(p[1] for p in quad))/image.height)))
        return Scene(boxes)

    def read_region(self, image, bounds, scale=3):
        """Read small angled card titles at full resolution; retain client coordinates."""
        left, top, right, bottom = bounds
        crop = image.crop((round(left*image.width), round(top*image.height),
                           round(right*image.width), round(bottom*image.height)))
        crop = crop.resize((crop.width*scale, crop.height*scale))
        result = self.read(crop)
        return Scene([TextBox(b.text, b.score, left+b.x*(right-left), top+b.y*(bottom-top),
                             b.width*(right-left), b.height*(bottom-top)) for b in result.boxes])

    def read_card_title(self, image, bounds, scale=3):
        """Recognize a tightly cropped title when ornate ribbons evade detection.

        The caller supplies a single title line, not the full card. Require the
        color and contrast-normalized reads to agree; card catalog matching is
        still the caller's responsibility. This does not change OCR thresholds.
        """
        from PIL import Image, ImageOps
        left, top, right, bottom = bounds
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError("标题区域必须位于画面范围内")
        if not isinstance(scale, int) or not 1 <= scale <= 4:
            raise ValueError("标题放大倍数必须为 1 到 4 的整数")
        crop = image.crop((round(left*image.width), round(top*image.height),
                           round(right*image.width), round(bottom*image.height))).convert("RGB")
        if crop.width < 2 or crop.height < 2:
            return Scene([])
        crop = crop.resize((crop.width*scale, crop.height*scale), Image.Resampling.BICUBIC)
        gray = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
        readings = []
        for variant in (crop, gray):
            # Bypass only detection/angle classification on the known title line.
            # Do not pass threshold kwargs: RapidOCR mutates global state for them.
            result, _ = self.ocr(np.array(variant)[:, :, ::-1].copy(), use_det=False, use_cls=False)
            if not result or len(result) != 1:
                return Scene([])
            text, score = result[0]
            if not isinstance(text, str) or len(normalized(text)) < 2 or not np.isfinite(score) or score < .85:
                return Scene([])
            readings.append((text, float(score)))
        if normalized(readings[0][0]) != normalized(readings[1][0]):
            return Scene([])
        return Scene([TextBox(readings[0][0], min(score for _, score in readings),
                              (left+right)/2, (top+bottom)/2, right-left, bottom-top)])

    def read_hover_title(self, image, scene, rules, expected_title=None, expected_stats=None):
        """Locate missed hover titles above visible enlarged rules, without guessing identity.

        Rules only locate a bounded search region. Returned titles still require
        the caller's independent card-name check; generic keywords never identify
        a card. Each candidate retains read_card_title's agreeing color/gray reads.
        """
        if not isinstance(rules, str):
            return Scene([])
        def clean(text):
            text = re.sub(r"<[^>]*>|\[x\]", "", text).lower()
            return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text)
        wanted_rules = clean(rules)
        candidates = [b for b in scene.boxes
                      if .2 < b.x < .8 and .6 < b.y < .91
                      and np.isfinite(b.score) and b.score >= .85
                      and .024 <= b.height <= .06 and .015 <= b.width <= .25
                      and len(clean(b.text)) >= 2 and clean(b.text) in wanted_rules]
        # Adjacent lines in one enlarged rules block describe the same anchor.
        # Favor its large lines and cap the total work at nine narrow windows.
        anchors = []
        for box in sorted(candidates, key=lambda b: (-b.height, -len(clean(b.text)), -b.score)):
            if any(abs(box.x-other.x) < .04 and abs(box.y-other.y) < .045 for other in anchors):
                continue
            anchors.append(box)
            if len(anchors) == 3:
                break
        titles = {}
        for anchor in anchors:
            for offset in (.065, .085, .105):
                center_y = anchor.y-offset
                if not .45 < center_y < .86:
                    continue
                bounds = (anchor.x-.065, center_y-.0275, anchor.x+.065, center_y+.0275)
                for box in self.read_card_title(image, bounds).boxes:
                    key = normalized(box.text)
                    if key not in titles or box.score > titles[key].score:
                        titles[key] = box
        # A lower, taller rules line can displace the old three windows from a
        # gold ribbon. Extra sampling is only allowed for a complete short
        # rules block, an exact expected name, and all three live minion values.
        if (not isinstance(expected_title, str) or len(normalized(expected_title)) < 2
                or not isinstance(expected_stats, dict) or set(expected_stats) != {"cost", "attack", "health"}
                or any(type(value) is not int or value < 0 for value in expected_stats.values())
                or expected_stats["health"] <= 0 or not 2 <= len(wanted_rules) < 15
                or normalized(expected_title) in titles):
            return Scene(list(titles.values()))
        visited = set()
        for anchor in anchors:
            # Include every enlarged line in this column, including lines not
            # present in the wanted text. A matching keyword inside another
            # card's longer effect must not become a complete rules block.
            block = sorted([b for b in scene.boxes if abs(b.x-anchor.x) < .06
                            and .6 < b.y < .91 and b.height >= .024 and b.score >= .65], key=lambda b: b.y)
            if (not 1 <= len(block) <= 4 or any(not np.isfinite(b.score) or b.score < .90
                    or not .024 <= b.height <= .06 or not .015 <= b.width <= .25 for b in block)
                    or block[-1].y-block[0].y > .12
                    or max(b.x for b in block)-min(b.x for b in block) >= .035
                    or clean("".join(b.text for b in block)) != wanted_rules):
                continue
            x = sum(b.x for b in block)/len(block)
            top = block[0].y
            key = (round(x, 5), round(top, 5))
            if key in visited:
                continue
            visited.add(key)
            for offset in (.091, .096, .101):
                center_y = top-offset
                if not .45 < center_y < .86:
                    continue
                bounds = (x-.065, center_y-.0275, x+.065, center_y+.0275)
                for box in self.read_card_title(image, bounds).boxes:
                    if normalized(box.text) != normalized(expected_title) or box.score < .85:
                        continue
                    stats = self.read_hover_stats(image, x, center_y)
                    if (isinstance(stats, dict) and set(stats) == set(expected_stats)
                            and all(type(value) is int for value in stats.values()) and stats == expected_stats):
                        titles[normalized(box.text)] = box
                        return Scene(list(titles.values()))
        return Scene(list(titles.values()))

    def read_card_stats(self, image, x, *, width=.018, height=.040):
        """Read all three printed minion values in a normal draft column, or None.

        The current three-card layout has fixed stat badges relative to its card
        center. Each badge needs independent color/gray agreement at >= .90.
        No character substitution, digit-only model alphabet, or card database
        is used; missing attack/health on a spell cannot produce partial stats.
        """
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not np.isfinite(x) or not .1 < x < .9:
            raise ValueError("卡牌列中心必须位于画面内部")
        centers = (("cost", x-.046, .232), ("attack", x-.046, .499), ("health", x+.046, .499))
        return self._read_stats_regions(image, centers, width, height)

    def read_draft_badge_detail(self, image, x):
        # On smaller badges the ornament above/below a digit can enter the
        # normal crop. Retain the full horizontal span in the first reading.
        full = self.read_card_stats(image, x, height=.036)
        if full is None:
            return None
        tight = [self.read_card_stats(image, x+offset, width=.016, height=.036)
                 for offset in (-.001, 0, .001)]
        complete = [reading for reading in tight if reading is not None]
        return full if complete and all(reading == full for reading in complete) else None

    def read_signature_card_stats(self, image, x):
        """Read all three badges in the observed full-art draft-card frame.

        Signature frames put mana higher and the health gem farther right than
        ordinary frames. Only the strict color/gray digit reader is reused;
        none of the printed values is supplied by the card catalog.
        """
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not np.isfinite(x) or not .1 < x < .9:
            raise ValueError("卡牌列中心必须位于画面内部")
        centers = (("cost", x-.046, .223), ("attack", x-.046, .499), ("health", x+.052, .499))
        return self._read_stats_regions(image, centers, .018, .040)

    def read_card_stats_consensus(self, image, x):
        """Resolve a tiny column-alignment error without guessing badge values.

        Every accepted sample still has six agreeing >= .90 digit reads. Two
        complete samples must agree; conflicting complete samples reject it.
        """
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not np.isfinite(x) or not .1 < x < .9:
            raise ValueError("卡牌列中心必须位于画面内部")
        readings = [self.read_card_stats(image, x+offset) for offset in (-.002, -.001, 0, .001, .002)]
        valid = [r for r in readings if r is not None]
        if len(valid) < 2 or any(r != valid[0] for r in valid):
            return None
        return valid[0]

    def read_draft_title_detail(self, image, box):
        """Native color/gray agreement for joint draft rules-and-stats evidence.

        This .80 reading cannot identify a card alone: the caller must also
        match complete rules, all printed stats and an unambiguous near name.
        """
        from PIL import ImageOps
        if (not isinstance(box, TextBox) or not isinstance(box.text, str)
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)
                           for v in (box.x, box.y, box.width, box.height, box.score))
                or not .16 < box.x < .67 or not .32 < box.y < .405
                or not .02 <= box.width <= .18 or not .02 <= box.height <= .065
                or box.score < .65 or len(normalized(box.text)) < 3):
            return Scene([])
        bounds = (box.x-box.width/2-.003, box.y-box.height/2-.003,
                  box.x+box.width/2+.003, box.y+box.height/2+.003)
        pixels = tuple(round(v*(image.width if i % 2 == 0 else image.height))
                       for i, v in enumerate(bounds))
        crop = image.crop(pixels).convert("RGB")
        readings = []
        for variant in (crop, ImageOps.autocontrast(crop.convert("L")).convert("RGB")):
            result = self.read(variant)
            if len(result.boxes) != 1:
                return Scene([])
            title = result.boxes[0]
            if (not np.isfinite(title.score) or title.score < .80
                    or len(normalized(title.text)) != len(normalized(box.text))):
                return Scene([])
            readings.append(title)
        first, second = readings
        if normalized(first.text) != normalized(second.text):
            return Scene([])
        left, top, right, bottom = pixels
        return Scene([TextBox(first.text, min(first.score, second.score),
                              (left+first.x*(right-left))/image.width,
                              (top+first.y*(bottom-top))/image.height,
                              first.width*(right-left)/image.width,
                              first.height*(bottom-top)/image.height)])

    def read_hover_stats(self, image, x, title_y):
        """Read enlarged hand-card badges anchored to its rules column and title."""
        if (isinstance(x, bool) or isinstance(title_y, bool)
                or not isinstance(x, (int, float)) or not isinstance(title_y, (int, float))
                or not np.isfinite(x) or not np.isfinite(title_y)
                or not .2 < x < .8 or not .45 < title_y < .86):
            return None
        centers = (("cost", x-.065, title_y-.192),
                   ("attack", x-.065, title_y+.181), ("health", x+.065, title_y+.181))
        return self._read_stats_regions(image, centers, .026, .055, narrow_width=.022)

    def recognition_characters(self):
        """Actual loaded model alphabet, never a card-specific spelling table."""
        decoder = getattr(getattr(self.ocr, "text_rec", None), "postprocess_op", None)
        characters = getattr(decoder, "character", None)
        if not isinstance(characters, (list, tuple)):
            return frozenset()
        return frozenset(c for c in characters if isinstance(c, str) and len(c) == 1)

    def read_package_hover_stats(self, image, title):
        """Badges of the observed large right-side package tooltip only."""
        if (not isinstance(title, TextBox) or not .65 < title.x < .78 or not .39 < title.y < .47
                or not .035 <= title.height <= .09 or not .04 <= title.width <= .18):
            return None
        centers = (("cost", title.x-.080, title.y-.247),
                   ("attack", title.x-.077, title.y+.228),
                   ("health", title.x+.086, title.y+.228))
        return self._read_stats_regions(image, centers, .035, .080)

    def read_package_hover_title_detail(self, image, box):
        """One shared title locator supplies two fresh >=.90 native reads."""
        from PIL import ImageOps
        if (not isinstance(box, TextBox) or not .65 < box.x < .78 or not .39 < box.y < .47
                or not .035 <= box.height <= .09 or not .04 <= box.width <= .18
                or box.score < .65 or len(normalized(box.text)) < 3):
            return Scene([])
        bounds = (box.x-box.width/2-.008, box.y-box.height/2-.008,
                  box.x+box.width/2+.008, box.y+box.height/2+.008)
        crop = image.crop(tuple(round(v*(image.width if i % 2 == 0 else image.height))
                                for i, v in enumerate(bounds))).convert("RGB")
        readings = []
        for variant in (crop, ImageOps.autocontrast(crop.convert("L")).convert("RGB")):
            result = self.read(variant)
            if len(result.boxes) != 1:
                return Scene([])
            title = result.boxes[0]
            if not np.isfinite(title.score) or title.score < .90 or len(normalized(title.text)) < 3:
                return Scene([])
            readings.append(title)
        first, second = readings
        if normalized(first.text) != normalized(second.text):
            return Scene([])
        # Keep the complete original ribbon geometry for badge offsets. The
        # recognizer can omit model-absent glyphs inside this same ribbon.
        return Scene([TextBox(first.text, min(first.score, second.score), box.x, box.y, box.width, box.height)])

    @staticmethod
    def package_hover_changed(before, after, slot_y):
        """Require a new right tooltip and exactly this newly highlighted row."""
        if before.size != after.size or slot_y not in (.303, .349, .396):
            return False
        first, second = np.asarray(before.convert("RGB")), np.asarray(after.convert("RGB"))
        h, w = first.shape[:2]
        def highlight(pixels, y):
            crop = pixels[int((y-.025)*h):int((y+.025)*h), int(.43*w):int(.575*w)].astype(float)
            if not crop.size:
                return 0.0
            return float(np.mean((crop[:,:,2] > 170) & (crop[:,:,1] > 140)
                                 & (crop[:,:,2] > crop[:,:,0]*1.2)))
        for y in (.303, .349, .396):
            a, b = highlight(first, y), highlight(second, y)
            if a >= .15 or (y == slot_y and (b < .25 or b-a < .20)) or (y != slot_y and b-a >= .10):
                return False
        a = first[int(.11*h):int(.71*h), int(.60*w):int(.84*w)].astype(float)
        b = second[int(.11*h):int(.71*h), int(.60*w):int(.84*w)].astype(float)
        return bool(a.size and np.mean(np.max(np.abs(a-b), axis=2) > 30) > .15)

    def read_ticket_cost(self, image, label_point):
        """Read the price above an already verified exact ticket-button label.

        The caller supplies the current high-confidence '通票' label, never
        a balance or a purchase label. Only its adjacent price badge is read;
        both native-crop color/gray recognitions must agree at >= .90.
        """
        if (not isinstance(label_point, (tuple, list)) or len(label_point) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)
                           for v in label_point)):
            return None
        x, y = label_point
        if not .65 < x < .9 or not .72 <= y <= .9:
            return None
        values = self._read_stats_regions(image, (("cost", x, y-.065),), .024, .060)
        return values["cost"] if values is not None else None

    def read_hover_title_detail(self, image, box):
        """Re-detect one enlarged title at native resolution for joint evidence.

        The screen-wide pass is downscaled and may lose a title's strokes.
        Its box only locates this crop: two fresh, agreeing detections must
        independently meet the joint fallback's .80 title confidence. This
        is not a standalone card identification; the caller still checks its
        name, competing hand names, complete rules and current stat badges.
        """
        from PIL import ImageOps
        if (not isinstance(box, TextBox) or not isinstance(box.text, str)
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)
                           for v in (box.x, box.y, box.width, box.height, box.score))
                or not .2 < box.x < .8 or not .45 < box.y < .86
                or not .025 <= box.width <= .25 or not .03 <= box.height <= .08
                or len(normalized(box.text)) < 2):
            return Scene([])
        bounds = (box.x-box.width/2-.008, box.y-box.height/2-.008,
                  box.x+box.width/2+.008, box.y+box.height/2+.008)
        if not (0 <= bounds[0] < bounds[2] <= 1 and 0 <= bounds[1] < bounds[3] <= 1):
            return Scene([])
        pixels = tuple(round(v*(image.width if i % 2 == 0 else image.height))
                       for i, v in enumerate(bounds))
        crop = image.crop(pixels).convert("RGB")
        gray = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
        readings = []
        for variant in (crop, gray):
            result = self.read(variant)
            if len(result.boxes) != 1:
                return Scene([])
            title = result.boxes[0]
            if (not np.isfinite(title.score) or title.score < .80
                    or len(normalized(title.text)) != len(normalized(box.text))):
                return Scene([])
            readings.append(title)
        first, second = readings
        if normalized(first.text) != normalized(second.text):
            return Scene([])
        left, top, right, bottom = pixels
        return Scene([TextBox(first.text, min(first.score, second.score),
                              (left+first.x*(right-left))/image.width,
                              (top+first.y*(bottom-top))/image.height,
                              first.width*(right-left)/image.width,
                              first.height*(bottom-top)/image.height)])

    def _read_stats_regions(self, image, centers, width, height, narrow_width=None):
        from PIL import Image, ImageOps
        regions = [(name, (x-width/2, y-height/2, x+width/2, y+height/2)) for name, x, y in centers]
        if any(not (0 <= b[0] < b[2] <= 1 and 0 <= b[1] < b[3] <= 1) for _, b in regions):
            return None
        stats = {}
        for name, bounds in regions:
            pixels = tuple(round(value*(image.width if i % 2 == 0 else image.height))
                           for i, value in enumerate(bounds))
            crop = image.crop(pixels).convert("RGB")
            if crop.width < 2 or crop.height < 2:
                return None
            crop = crop.resize((crop.width*3, crop.height*3), Image.Resampling.BICUBIC)
            gray = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
            readings = []
            for variant in (crop, gray):
                result, _ = self.ocr(np.array(variant)[:, :, ::-1].copy(), use_det=False, use_cls=False)
                if not result or len(result) != 1:
                    return None
                text, score = result[0]
                if (not isinstance(text, str) or not re.fullmatch(r"0|[1-9][0-9]?", text.strip())
                        or not np.isfinite(score) or score < (.50 if narrow_width else .90)):
                    return None
                readings.append((text.strip(), float(score)))
            if readings[0][0] != readings[1][0]:
                return None
            if min(score for _, score in readings) < .90:
                # Only hand badges opt in. A weak full-width agreement is a
                # locator, never an accepted value. One smaller native crop
                # must independently read the SAME complete integer twice at
                # >=.90; trimming "12" to a confident "2" cannot pass.
                if not isinstance(narrow_width, (int, float)) or not 0 < narrow_width < width:
                    return None
                x = (bounds[0]+bounds[2])/2
                tight = (round((x-narrow_width/2)*image.width), pixels[1],
                         round((x+narrow_width/2)*image.width), pixels[3])
                native = image.crop(tight).convert("RGB")
                for variant in (native, ImageOps.autocontrast(native.convert("L")).convert("RGB")):
                    result, _ = self.ocr(np.array(variant)[:, :, ::-1].copy(), use_det=False, use_cls=False)
                    if not result or len(result) != 1:
                        return None
                    text, score = result[0]
                    if (not isinstance(text, str) or text.strip() != readings[0][0]
                            or not np.isfinite(score) or score < .90):
                        return None
            stats[name] = int(readings[0][0])
        return stats
