"""Explainable Arena drafting from printed cards and the already drafted deck.

Scores are local heuristics, not win rates or a copied statistical tier list.
An offer is a CardID or a sequence of CardIDs (the full legendary package).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

from .cards import Cards, plain_text
from .strategy_library import arena_plan
from .paladin import PURE_PAYOFFS, is_aura_card


NUMBERS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}
TRIBES = {"BEAST": "野兽", "DEMON": "恶魔", "DRAGON": "龙", "ELEMENTAL": "元素",
          "MECHANICAL": "机械", "MURLOC": "鱼人", "NAGA": "纳迦", "PIRATE": "海盗",
          "QUILBOAR": "野猪人", "UNDEAD": "亡灵"}


def number(value: str) -> int:
    return int(value) if value.isdigit() else NUMBERS.get(value, 1)


def battlecry_self_damage(text: str) -> int:
    """Only an unconditional, self-targeted battlecry with static keywords."""
    keywords = r"(?:嘲讽|突袭|冲锋|圣盾|吸血|剧毒|风怒|复生|免疫|受到的所有伤害翻倍)[。 ，,；;]*"
    match = re.fullmatch(rf"(?:{keywords})*战吼[：:]对(?:本随从|自身|自己)造成\s*(\d+)\s*点伤害[。！!]?"
                         rf"(?:{keywords})*", plain_text(text))
    return int(match[1]) if match else 0


def enemy_damage_text(text: str) -> str:
    """Explicit self damage is not coverage for an opposing threat."""
    return re.sub(r"对(?:本随从|自身|自己|你的英雄)造成\s*\d+\s*点伤害", "", text)


def printed_deployed_body(card: dict):
    """Printed-body lower bound for the one supported self-damage effect."""
    health = card.get("health", 0)
    mechanics = set(card.get("mechanics", []))
    text = plain_text(card.get("text", ""))
    amount = battlecry_self_damage(text) if card.get("type") == "MINION" else 0
    if amount and "IMMUNE" not in mechanics:
        if "DIVINE_SHIELD" in mechanics:
            mechanics.remove("DIVINE_SHIELD")
        else:
            health = max(0, health - amount * (2 if "受到的所有伤害翻倍" in text else 1))
    return health, mechanics, amount


@dataclass
class DraftScore:
    index: int
    card_ids: list[str]
    score: float
    reasons: list[str] = field(default_factory=list)
    components: dict[str, float] = field(default_factory=dict)
    unknown_ids: list[str] = field(default_factory=list)


@dataclass
class Features:
    cost: int
    body: bool
    early: bool
    removal: bool
    aoe: bool
    resources: float
    survival: bool
    tribes: set[str]
    triggered_removal: bool = False


class DraftAdvisor:
    def __init__(self, cards: Cards):
        self.cards = cards

    @staticmethod
    def _tribe_payoff(text: str, label: str) -> bool:
        return bool(re.search(
            rf"(?:你的(?:其他)?|友方){label}|"
            rf"如果[^。；]*(?:有|控制|使用过|召唤过)[^。；]*{label}|"
            rf"(?:每当|在你)[^。；]*(?:使用|召唤)[^。；]*{label}", text))

    @staticmethod
    def features(card: dict) -> Features:
        text = plain_text(card.get("text", ""))
        cost = int(card.get("cost", 0))
        mechanics = set(card.get("mechanics", []))
        minion = card.get("type") == "MINION"
        deployed_health, _, self_damage = printed_deployed_body(card)
        vanishes_at_start = "对战开始时" in text and "消失" in text
        # A cheap draw/buff spell is not a two-drop. Delayed/symmetric summons
        # likewise cannot be relied on to contest the board on curve.
        summon = ("召唤" in text and not any(t in text for t in ("对手", "下个回合", "休眠", "亡语", "如果"))
                  and not re.search(r"[一二两三四五六\d]+回合后", text))
        body = ((minion and card.get("attack", 0) > 0 and not any(t in text for t in ("休眠", "无法攻击"))) or summon) and not vanishes_at_start
        if minion and self_damage and deployed_health <= 0:
            body = False
        damage = bool(re.search(r"造成\s*\d+\s*点伤害", enemy_damage_text(text)))
        # A weapon's "after your hero attacks and kills a minion, draw" is a
        # reward condition, not an additional unconditional destroy effect.
        effect_text = re.sub(r"(?:在|每当|如果)[^。]*?消灭[^。]*?(?:后|时)[，,]?", "", text)
        removal = damage or any(t in effect_text for t in ("消灭一个", "消灭所有", "变形"))
        triggered_removal = removal and bool(re.search(
            r"(?:在|每当|当)[^。]*(?:后|时)[，,][^。]*(?:造成\s*\d+\s*点伤害|消灭)", effect_text))
        removal = removal and not triggered_removal
        # 'After adjacent minions attack, deal 1 to a random enemy' is a
        # single-target trigger, not an AOE just because it says 'adjacent'.
        aoe = removal and bool(re.search(r"对(?:所有|每个|(?:其)?相邻)[^。]*伤害|消灭所有", effect_text))
        if card.get("id") == "TIME_EVENT_300":
            # Its deathrattle summons Doomsayer, whose next-turn symmetric clear
            # is neither immediate removal nor a guaranteed friendly advantage.
            removal = aoe = triggered_removal = False
        if card.get("id") == "TTN_754":
            # Hungry Kraken destroys a FRIENDLY minion; the delayed copy is
            # not coverage for an opposing threat.
            removal = aoe = triggered_removal = False
        if card.get("id") in {"TTN_927", "TIME_EVENT_301", "BE_055", "CATA_200", "BE_550"}:
            # Friendly Treant transformation and symmetric random destruction
            # are not reliable enemy removal coverage.
            removal = aoe = triggered_removal = False
        resources = 0.0
        resource_events = [(m.start(), number(m[1])) for m in re.finditer(r"(?:抽|获取|获得)([一二两三四五六\d]+)张", text)]
        resource_events += [(m.start(), 1) for m in re.finditer(r"发现(?!的|效果|过|次数|时|后)", text)]
        for start, count in resource_events:
            prefix = text[text.rfind("。", 0, start) + 1:start]
            conditional = any(t in prefix for t in ("亡语", "如果", "当它死亡", "每当", "下个回合", "流放：", "连击："))
            conditional = conditional or bool(re.search(r"在[^。]*后", prefix))
            resources += count * (.65 if conditional else 1)
        if card.get("id") == "BE_150":
            # Coil Carrier puts its Discover on top of the deck. The next
            # natural draw is replaced; this is not an extra card in hand.
            resources = 0
        tribes = set(card.get("races", [])) | ({card["race"]} if card.get("race") else set())
        survival = bool(mechanics & {"TAUNT", "LIFESTEAL"}) or any(t in text for t in ("恢复", "护甲"))
        if minion and self_damage and deployed_health <= 0:
            survival = False
        return Features(cost, body, body and cost <= 2, removal, aoe, min(resources, 4), survival, tribes, triggered_removal)

    def profile(self, deck: list[str] | tuple[str, ...]) -> dict:
        known = [self.cards.get(cid) for cid in deck if self.cards.get(cid)]
        features = [self.features(card) for card in known]
        spells = sum(card.get("type") == "SPELL" for card in known)
        has_aura = any(is_aura_card(c) for c in known)
        return {
            "size": len(deck), "known": len(known),
            "early_board": sum(f.early for f in features),
            "curve": dict(Counter(min(f.cost, 7) for f in features if f.body)),
            "removal": sum(f.removal for c, f in zip(known, features) if c["id"] != "TIME_019" or has_aura),
            "aoe": sum(f.aoe for c, f in zip(known, features) if c["id"] != "TIME_019" or has_aura),
            "resources": sum(f.resources > 0 and (card.get("id") != "YOG_518" or spells >= 5)
                             for card, f in zip(known, features)),
            "survival": sum(f.survival for f in features),
            "expensive": sum(f.cost >= 6 for f in features),
        }

    def _base(self, card: dict) -> tuple[float, list[str]]:
        f = self.features(card)
        text = plain_text(card.get("text", ""))
        kind = card.get("type", "")
        mechanics = set(card.get("mechanics", []))
        reasons = []
        vanishes_at_start = "对战开始时" in text and "消失" in text
        if kind == "MINION" and vanishes_at_start:
            # Broxigar is absent from the playable deck until all four portals
            # have been drawn, played and cleared. A 2-mana 12/12 is NOT an
            # available early body; its guaranteed support cards score separately.
            score = 32
            mechanics.discard("CHARGE")
            reasons.append("对战开始时消失，按需要完成条件的延迟终结评估，不能当作低费身材")
        elif kind == "MINION":
            attack = card.get("attack", 0)
            health, mechanics, self_damage = printed_deployed_body(card)
            if self_damage:
                reasons.append(f"战吼对自身造成{self_damage}点伤害后，按剩余{health}点生命与实际圣盾状态估值；不计为敌方解牌")
            if "受到的所有伤害翻倍" in text:
                health /= 2
                reasons.append("受到伤害翻倍，按一半等效生命计算站场身材")
            # Compare bodies within their mana bracket instead of simply taking
            # the largest minion. Large vanilla bodies lose tempo flexibility.
            score = 48 + max(-24, min(20, (attack + health - (2 * f.cost + 1)) * 3))
            score -= max(0, f.cost - 5) * 1.8
            if attack == 0:
                score -= 9
            if self_damage and health <= 0:
                score = min(score, 12)
                mechanics.clear()
                reasons.append("已知战吼自伤后不能存活，不计站场或嘲讽保护")
            reasons.append(f"{f.cost}费 {attack}/{health}，按同费用身材比较")
        elif kind == "WEAPON":
            attack = card.get("attack", 0)
            charges = card.get("durability") or card.get("health", 1)
            score = 42 + min(24, attack * charges * 2.3) - f.cost * 2
            reasons.append("武器按多次解场能力评估，英雄生命仍由对战策略判断")
        else:
            score = 30 - f.cost * 1.2
        bonus = {"RUSH": 9, "CHARGE": 7, "DIVINE_SHIELD": 8, "TAUNT": 4,
                 "LIFESTEAL": 5, "POISONOUS": 7, "REBORN": 7, "WINDFURY": 5,
                 "TITAN": 18, "TRADEABLE": 3, "DISCOVER": 0}
        score += sum(value for key, value in bonus.items() if key in mechanics)
        damage = re.search(r"造成\s*(\d+)\s*点伤害", enemy_damage_text(text))
        if f.removal or f.triggered_removal:
            amount = int(damage[1]) if damage else 0
            effect = 14 + min(12, amount * 2) + (10 if "消灭" in text or "变形" in text else 0)
            if "随机" in text:
                effect *= .65
            if "如果" in text:
                effect *= .75
            if f.triggered_removal:
                effect *= .65
            score += effect + (8 if f.aoe else 0)
            reasons.append("伤害需未来触发，不计为即时解牌或清场" if f.triggered_removal else
                           "具有清场能力" if f.aoe else "具有伤害或移除能力")
        if f.resources:
            score += 10 * f.resources
            reasons.append("可以补充手牌，条件收益已折算")
            if "下个回合" in text:
                reasons.append("补牌延迟到下一回合，不能立即衔接使用")
            if "流放：" in text or "连击：" in text:
                reasons.append("补牌依赖流放或连击条件，并非无条件收益")
        if card.get("id") == "BE_150":
            reasons.append("发现牌置于牌库顶，仅调整后续抽牌，不计即时新增手牌")
        if card.get("id") == "TIME_EVENT_300":
            reasons.append("亡语生成末日预言者，下一回合才对称清场，不当作即时单边AOE")
        if card.get("id") == "TTN_754":
            reasons.append("战吼消灭友方随从，亡语才归还复制；不能算作敌方解牌")
        if card.get("id") == "TTN_927":
            reasons.append("战吼只变形友方树人，不算敌方解牌，也不假定一定有树人")
        if card.get("id") == "TIME_EVENT_301":
            reasons.append("随机消灭其他随从包括己方，不计可靠单边解牌或保证龙牌重复收益")
        returned = re.search(r"(?:选择|将)([一二两三四\d]+)张你的手牌洗入你的牌库", text)
        if returned:
            # Use the existing ten-point card-resource unit in the opposite
            # direction. A later discounted redraw does not keep it in hand now.
            score -= number(returned[1]) * 10
            reasons.append("战吼强制将手牌洗回牌库，扣除当前手牌资源；未来减费不算即时补牌")
        if kind != "MINION" and f.body:
            summoned = re.search(r"([一二两三四五六\d]+)(?:个|只).*?(\d+)\s*/\s*(\d+)", text)
            if summoned:
                bodies = number(summoned[1]) * (int(summoned[2]) + int(summoned[3]))
                score += min(30, bodies * 2.4)
            else:
                score += 12
        if "DEATHRATTLE" in mechanics and not f.resources and card.get("id") != "TIME_EVENT_300":
            score += 3  # No invented body/value for an unknown deathrattle.
        overload = re.search(r"过载[：:]?\s*[（(]?(\d+)", text)
        if overload:
            score -= int(overload[1]) * 4
            reasons.append("过载占用下一回合法力")
        if "休眠" in text:
            score -= 7
            reasons.append("休眠收益不能当作立即站场")
        if "无法攻击" in text:
            score -= 16
        if "对你的英雄造成" in text:
            score -= 5
        if kind == "SPELL" and not any((f.removal, f.resources, f.body)):
            reasons.append("复杂法术尚无完整规则模型，保守估值")
        if card.get("id") == "BE_550":
            # Two guaranteed copies at full space. The deathrattles are reach,
            # not immediate removal. Discount the board space requirement.
            score += 2 * (card.get("attack", 0) + card.get("health", 0)) * 2
            reasons.append("有空位时战吼额外召唤两个复制，亡语伤害不计入即时解牌")
        if card.get("id") == "BE_085":
            score += 18
            reasons.append("两回合后获得两个2/4嘲讽，折算延迟收益，不能填本回合站场")
        return score, reasons

    def _context(self, card: dict, deck: list[str], hero_class: str) -> tuple[dict[str, float], list[str]]:
        f = self.features(card)
        profile = self.profile(deck)
        plan = arena_plan(hero_class, profile)
        known = [self.cards.get(cid) for cid in deck if self.cards.get(cid)]
        spells = sum(c.get("type") == "SPELL" for c in known)
        resource_condition_met = card.get("id") != "YOG_518" or spells >= 5
        text = plain_text(card.get("text", ""))
        progress = min(1.0, len(deck) / 27)
        expected_fraction = max(.15, len(deck) / 30)
        parts = {"curve": 0.0, "coverage": 0.0, "synergy": 0.0, "constraints": 0.0}
        reasons = []
        if hero_class == "PALADIN":
            neutrals = sum(c.get("cardClass") == "NEUTRAL" for c in known)
            pure = sum(c["id"] in PURE_PAYOFFS for c in known)
            auras = sum(is_aura_card(c) for c in known)
            if card["id"] in PURE_PAYOFFS:
                if neutrals:
                    parts["constraints"] -= min(12, 3 + neutrals * 2)
                    reasons.append(f"本轮已选{neutrals}张中立牌，纯净奖励只能在这些牌离开牌库后触发")
                elif len(known) == len(deck):
                    parts["synergy"] += 2 + progress * (14 if card["id"] == "JAIL_035" else 8)
                    reasons.append("已确认的牌均非中立，按选牌进度折算纯净收益")
            elif card.get("cardClass") == "NEUTRAL" and not neutrals and pure:
                parts["constraints"] -= min(14, pure * (2 + 5 * progress))
                reasons.append(f"首张中立牌会影响已选的{pure}张纯净收益牌")
            if card["id"] == "TIME_019":
                parts["synergy"] += min(10, 4 * auras) if auras else -7
                reasons.append(f"时间流具象的战吼取决于场上光环，本轮已选{auras}张光环")
        if f.early:
            shortage = plan.early * expected_fraction - profile["early_board"]
            parts["curve"] += max(-6, min(15, shortage * (1.3 + 1.5 * progress)))
            if shortage > 0:
                reasons.append(f"已选{len(deck)}张仅{profile['early_board']}张低费站场，补前期曲线")
            if f.cost == 2 and profile["known"] >= 8:
                # A pile of one-drops cannot contest turn two like a full two-drop.
                gap = 5 * expected_fraction - profile["curve"].get(2, 0)
                parts["curve"] += max(-3, min(7, gap * 2))
                if gap > 0:
                    reasons.append(f"现有{profile['curve'].get(2, 0)}张二费站场，补足二回合行动")
        elif f.body and f.cost in (3, 4, 5):
            target = {3: 5, 4: 4, 5: 3}[f.cost]
            shortage = target * expected_fraction - profile["curve"].get(f.cost, 0)
            parts["curve"] += max(-5, min(8, shortage * (1 + progress)))
            if f.cost == 5 and shortage < 0:
                reasons.append(f"已有{profile['curve'].get(5, 0)}张五费站场，避免继续挤占中期费用曲线")
        if f.cost >= 6:
            excess = profile["expensive"] - plan.expensive * expected_fraction
            parts["curve"] -= max(0, excess) * (1.7 + progress)
            if excess > 0:
                reasons.append("高费牌已偏多，避免前期卡手")
        for trait, key, target, weight in ((f.removal, "removal", plan.removal, 2.5), (f.aoe, "aoe", 2, 4),
                                          (f.resources > 0 and resource_condition_met, "resources", plan.refill, 2), (f.survival, "survival", 4, 1.5)):
            if trait:
                parts["coverage"] += max(-2, min(9, (target * expected_fraction - profile[key]) * weight))
        if card.get("id") == "YOG_518":
            if not resource_condition_met:
                parts["constraints"] -= f.resources * 10
                reasons.append(f"已选仅{spells}张法术，不假定未来能补足五法术条件；撤销条件抽牌加分")
            else:
                reasons.append(f"已有{spells}张法术可支持条件，但仍须实际施放五张才抽牌")
        for tribe, label in TRIBES.items():
            # Merely being a Beast is not synergy. There must be a payoff which
            # explicitly mentions our tribe or requires another card of that tribe.
            payoff = self._tribe_payoff(text, label)
            if not payoff:
                continue
            support = sum(tribe in self.features(c).tribes for c in known)
            value = min(9, support * 1.8) - (4 if support == 0 else 0)
            parts["synergy"] += value
            reasons.append(f"{label}条件已有{support}张支持，不假定未来一定能选到")
        # Adding a tribe card can make an already drafted payoff more reliable.
        for tribe in f.tribes:
            label = TRIBES.get(tribe)
            if label:
                payoffs = sum(self._tribe_payoff(plain_text(c.get("text", "")), label) for c in known)
                parts["synergy"] += min(5, payoffs * 1.5)
        def singleton_payoff(rules):
            return "没有相同" in rules or "没有重复" in rules

        if singleton_payoff(text):
            # Names catch Core/reprint IDs with the same functional identity.
            identities = [c.get("name", c["id"]) for c in known] + [card.get("name", card["id"])]
            duplicates = sum(n - 1 for n in Counter(identities).values() if n > 1)
            if duplicates:
                parts["constraints"] -= min(25, 8 + duplicates * 4)
                reasons.append(f"无重复条件与现有{duplicates}张重复牌冲突")
        identity = card.get("name") or card["id"]
        previous = [c.get("name") or c["id"] for c in known]
        if identity in previous and len(set(previous)) == len(previous):
            payoffs = sum(singleton_payoff(plain_text(c.get("text", ""))) for c in known)
            if payoffs:
                parts["constraints"] -= min(24, 12 * payoffs)
                reasons.append(f"这将是首个重复牌名，影响已选的{payoffs}张无重复收益牌")
        if "没有随从" in text:
            minions = sum(c.get("type") == "MINION" for c in known)
            if minions:
                parts["constraints"] -= min(20, 4 + minions * 1.2)
                reasons.append("无随从条件与已选随从冲突，不能假定条件生效")
        classes = set(card.get("classes", [])) | ({card["cardClass"]} if card.get("cardClass") else set())
        if hero_class and classes - {"NEUTRAL"} and hero_class.upper() not in classes:
            reasons.append("跨职业供选以客户端为准，未因职业不符擅自排除")
        return parts, reasons

    def rank(self, offers: list[str | list[str]], deck: list[str] | tuple[str, ...] = (),
             hero_class: str = "") -> list[DraftScore]:
        ranked = []
        for index, offer in enumerate(offers):
            ids = [offer] if isinstance(offer, str) else list(offer)
            missing = [cid for cid in ids if not self.cards.get(cid)]
            if not ids:
                missing = ["<empty offer>"]
            if missing:
                ranked.append(DraftScore(index, ids, -10000, ["套组认牌不完整，需重新读取"], {}, missing))
                continue
            totals = {"base": 0.0, "curve": 0.0, "coverage": 0.0, "synergy": 0.0, "constraints": 0.0}
            reasons = [f"比较完整{len(ids)}张套组的平均质量"] if len(ids) > 1 else []
            for position, cid in enumerate(ids):
                card = self.cards.get(cid)
                base, why = self._base(card)
                # Other members of this same guaranteed package count as real
                # support. All members use the same context regardless of order.
                context = list(deck) + ids[:position] + ids[position + 1:]
                parts, extra = self._context(card, context, hero_class)
                totals["base"] += base
                for key, value in parts.items():
                    totals[key] += value
                reasons.extend(f"{card.get('name', cid)}：{reason}" for reason in why + extra)
            totals = {key: round(value / len(ids), 3) for key, value in totals.items()}
            if any(not self.cards.get(cid) for cid in deck):
                reasons.append("已选牌有未识别项，曲线与配合估计不完整")
            ranked.append(DraftScore(index, ids, round(sum(totals.values()), 3), reasons, totals))
        return sorted(ranked, key=lambda offer: (-offer.score, offer.index))

    def choose(self, offers: list[str | list[str]], deck: list[str] | tuple[str, ...] = (),
               hero_class: str = "") -> DraftScore | None:
        ranked = self.rank(offers, deck, hero_class)
        if not ranked or any(offer.unknown_ids for offer in ranked):
            return None
        return ranked[0]

    def choose_class(self, classes: list[str]) -> tuple[str, str]:
        # Prefer effects this battle engine actually handles; these are explicitly
        # NOT contemporary class win rates. No claim of metagame optimality.
        coverage = {"MAGE": 10, "DEMONHUNTER": 9, "WARRIOR": 8, "PALADIN": 8,
                    "HUNTER": 7, "PRIEST": 7, "DRUID": 6, "SHAMAN": 5,
                    "WARLOCK": 5, "ROGUE": 5, "DEATHKNIGHT": 4}
        if not classes:
            return "", "尚未识别职业选项"
        selected = max(classes, key=lambda cls: coverage.get(cls.upper().replace("_", ""), 0))
        return selected, "按当前战斗引擎对定向伤害、武器和基础英雄技能的支持选择；这是实现覆盖偏好，不是当前胜率榜"
