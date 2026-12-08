"""Visible-state, legal-option policy; no hidden information or simulated random outcomes.

Includes the actual local '快攻瞎' deck's portal, weapon, summon and draw interactions.
Attack planning is a bounded visible-board search, re-planned after every real action.
This is deliberately not represented as a complete Hearthstone simulator.
"""
from __future__ import annotations

import re
from copy import copy
from dataclasses import dataclass

from .cards import Cards, plain_text
from . import old_gods, paladin, standard_tactics, wild_tactics
from .config import DECK_FORMATS
from .core_strategy import assess_deck
from .deck_state import DeckInventory, visible_deck_card
from .draft import DraftAdvisor, battlecry_self_damage
from .state import Choice, Entity, GameState, Option
from .strategy_library import (CLASS_NAMES, DATA_VERSION, PAIRED_KEEPS, STYLE_NAMES, DeckGuide,
                               arena_plan, current_card_rules, curve_style, observed_opponent, study_for)


@dataclass
class Action:
    kind: str
    source: int = 0
    target: int = 0
    choice_index: int = -1
    score: float = 0
    reason: str = ""
    sub_index: int = -1
    option_index: int = -1


PORTALS = {"TIME_020t2", "TIME_020t3", "TIME_020t4", "TIME_020t5"}
PORTAL_DEMONS = {"TIME_020t2t", "TIME_020t3t", "TIME_020t4t", "TIME_020t5t"}
YOGG_ABILITIES = {"YOG_516t", "YOG_516t2", "YOG_516t3"}
LOCATION_TARGETED = {"BE_561": False, "JAIL_877": False, "BE_251": False,
                     "CORE_REV_990": True, "REV_990": True}


class Policy:
    def __init__(self, cards: Cards, strategy="aggro"):
        self.cards = cards
        self.strategy = strategy
        self.last_candidates: list[Action] = []
        self.guide: DeckGuide | None = None
        self.deck_match = None
        self.core_plan = None
        self.unmet_core = ""
        self.inventory = None
        self.starting_deck = None
        self.style = ""
        self.profile_name = "通用曲线"
        self.data_version = None
        self.opponent_guide = None
        self.paladin_deck = None
        self.study = None
        self.tactics = None

    def hero_class(self, state, owner):
        hero = self.hero(state, owner)
        if not hero:
            return ""
        label = self.card(hero).get("cardClass") or hero.tags.get("CLASS", "")
        return label if label in CLASS_NAMES else ""

    def bind_deck(self, state, data_version=None, deck_code="", arena_deck=(), arena_class="", *, field=False,
                  mechanics=False):
        hero = self.hero_class(state, state.local_id)
        self.data_version = data_version
        self.opponent_guide = None
        self.paladin_deck = None
        self.guide = None
        self.deck_match = None
        self.core_plan = None
        self.unmet_core = ""
        self.inventory = None
        self.starting_deck = None
        self.study = None
        self.tactics = None
        self.style = ""
        self.profile_name = "通用曲线"
        if state.game_type == "GT_ARENA":
            known = arena_deck if hero and arena_class == hero else ()
            plan = arena_plan(hero, DraftAdvisor(self.cards).profile(known))
            self.style = plan.style
            self.profile_name = f"竞技场·{CLASS_NAMES.get(hero, '未知职业')}·{STYLE_NAMES[plan.style]}"
        elif state.format_type in DECK_FORMATS and state.game_type in ("GT_CASUAL", "GT_RANKED"):
            if (field or mechanics) and hero and data_version == DATA_VERSION and current_card_rules(self.cards):
                self.tactics = {"FT_STANDARD": standard_tactics, "FT_WILD": wild_tactics}.get(state.format_type)
            actual, self.deck_match, self.core_plan, self.unmet_core = assess_deck(
                self.cards, deck_code, hero, data_version, state.format_type, field=bool(self.tactics))
            if actual is not None:
                self.inventory = DeckInventory(self.cards, actual)
                self.starting_deck = self.inventory.main
            self.guide = self.deck_match.guide if self.deck_match else None
            if self.guide:
                self.style = self.guide.style
                self.profile_name = self.guide.name
                if self.guide.code and not self.deck_match.exact:
                    self.profile_name += f" · 实际变体（{self.deck_match.overlap}/{self.deck_match.total}）"
                if field and self.tactics:
                    self.study = study_for(self.guide, state.format_type)
            elif self.starting_deck and data_version == DATA_VERSION and current_card_rules(self.cards):
                if self.core_plan:
                    self.style = self.core_plan.style
                    self.profile_name = f"{self.core_plan.name} · 核心打法"
                else:
                    profile = DraftAdvisor(self.cards).profile(list(self.starting_deck.elements()))
                    self.style = curve_style(profile)
                    self.profile_name = f"{CLASS_NAMES[hero]} · 实际曲线 · {STYLE_NAMES[self.style]}"
            if self.family in ("pure-paladin", "cta-paladin"):
                self.paladin_deck = paladin.starting_deck(self.cards, actual)

    @property
    def family(self):
        return self.guide.family if self.guide else self.core_plan.family if self.core_plan else ""

    @property
    def core_cards(self):
        evidence = self.deck_match or self.core_plan
        return evidence.core_cards if evidence else ()

    def remaining_matching(self, state, predicate):
        return DeckInventory.remaining(self.cards, state, self.inventory, predicate)

    def visible_deck_cards(self, state):
        if not state.local_id:
            return []
        return [card for e in state.group(state.local_id, "DECK") if (card := visible_deck_card(self.cards, e))]

    def remaining_copies(self, state, eligible_ids):
        keys = {self.cards.printing_key(cid) for cid in eligible_ids}
        if not keys:
            return 0
        return self.remaining_matching(state, lambda card: self.cards.printing_key(card["id"]) in keys)

    def is_deck_core(self, card_id):
        return any(self.cards.same_printing(card_id, cid) for cid in self.core_cards)

    def _quest_opener(self, entity):
        return self.mechanic(entity, "QUEST") or self.text(entity).startswith("任务线：")

    def _face_pressure(self):
        weight = {"tempo": 2.6, "burn": 2.5, "control": 1.0, "ramp": 1.2,
                  "value": 1.4, "midrange": 1.5}.get(self.style, 2.2 if self.strategy == "aggro" else 1.5)
        if self.opponent_guide:
            weight += {"tempo": -.55, "burn": -.4, "control": .45}.get(self.opponent_guide.style, 0)
            opponent = self.opponent_guide.study
            if (self.study and self.deck_match and self.deck_match.exact and self.guide.study is self.study
                    and opponent and any(name == opponent.archetype and rate <= 45 and games >= 100
                                         for name, rate, games in self.study.matchups)):
                if opponent.style in ("control", "value") and self.style in ("tempo", "burn", "midrange"):
                    weight += .45
                elif opponent.style == "tempo" and self.style in ("value", "control", "ramp"):
                    weight -= .35
        return weight

    def _read_opponent(self, state):
        if (self.data_version != DATA_VERSION or state.format_type not in DECK_FORMATS
                or state.game_type not in ("GT_RANKED", "GT_CASUAL") or not state.local_id):
            return None
        owner = 3 - state.local_id
        plays = state.played_card_ids.get(owner, set())
        if len(plays) < 2 or not current_card_rules(self.cards):
            return None
        public = {e.card_id for e in state.entities.values() if e.controller == owner
                  and e.zone in ("PLAY", "GRAVEYARD") and e.card_id in plays
                  and not any(e.num(tag) for tag in ("CREATOR", "DISPLAYED_CREATOR", "TRANSFORMED_FROM_CARD"))}
        return observed_opponent(self.hero_class(state, owner), public, state.format_type, field=bool(self.tactics))

    def card(self, entity: Entity):
        return self.cards.get(entity.card_id)

    def text(self, entity: Entity):
        if entity.num("ASSEMBLED_MINION"):
            parts = self._assembled_parts(entity)
            return "".join(parts) if parts else ""
        return plain_text(self.card(entity).get("text", ""))

    def _assembly_parts(self, card_id):
        """The verified Assemble trigger/payload vocabulary, not full card rules."""
        text = plain_text(self.cards.get(card_id).get("text", ""))
        triggers = {"流放：", "战吼：", "亡语：", "突袭。亡语：", "战吼：如果你控制着其他机械，",
                    "在你的回合中，在一个敌方随从死亡后，"}
        for payload in ("抽一张牌。", "发现一张机械牌。", "对所有敌方随从造成1点伤害。",
                        "在本回合结束时，召唤一个本随从的复制。", "获得+2/+2和一项随机额外效果。"):
            if text.endswith(payload) and text[:-len(payload)] in triggers:
                return text[:-len(payload)], payload
        return None

    def _assembled_parts(self, entity):
        parts = self._assembly_parts(entity.card_id)
        if parts is None:
            return None
        parts = list(parts)
        replaced = False
        for index, key in enumerate(("CRAFTABLE_FIRST_HALF_DBID", "CRAFTABLE_SECOND_HALF_DBID")):
            raw = entity.tags.get(key, "0")
            if not isinstance(raw, str) or not re.fullmatch(r"0|[1-9][0-9]*", raw):
                return None
            dbf = int(raw)
            if dbf == 1:  # Offer marker, not a valid output donor DBF.
                return None
            if dbf:
                replaced = True
                donor = self.cards.by_dbf.get(dbf)
                replacement = self._assembly_parts(donor["id"]) if donor else None
                if replacement is None:
                    return None
                parts[index] = replacement[index]
        if entity.num("ASSEMBLED_MINION") and not replaced:
            return None
        simple_triggers = {"流放：", "战吼：", "亡语：", "突袭。亡语：", "战吼：如果你控制着其他机械，"}
        simple_payloads = {"抽一张牌。", "发现一张机械牌。", "对所有敌方随从造成1点伤害。"}
        if parts[0] not in simple_triggers or parts[1] not in simple_payloads:
            # The older real Paladin defense contains BE_734 + BE_996's
            # payload: a battlecry that ALREADY gave its 5/4 and Windfury.
            # Its current live tags are known; never predict that random gain
            # for a hand card or permit the donor's ongoing death trigger.
            resolved_buff = (parts == ["战吼：", "获得+2/+2和一项随机额外效果。"]
                             and entity.zone == "PLAY" and not entity.num("JUST_PLAYED")
                             and entity.num("NUM_TURNS_IN_PLAY") > 0)
            if not resolved_buff:
                return None
        return tuple(parts)

    def _assembly_immediate(self, entity, state, parts):
        trigger, _ = parts
        if trigger == "战吼：":
            return True
        if trigger == "战吼：如果你控制着其他机械，":
            return any("MECHANICAL" in (set(self.card(e).get("races", [])) |
                                       {self.card(e).get("race", "")})
                       for e in self.board(state, state.local_id) if e.id != entity.id)
        hand = state.group(state.local_id, "HAND")
        return bool(trigger == "流放：" and hand and entity.id in (hand[0].id, hand[-1].id))

    def mechanic(self, entity: Entity, key: str) -> bool:
        if key in entity.tags:
            return entity.num(key) > 0
        if entity.num("ASSEMBLED_MINION"):
            parts = self._assembled_parts(entity)
            if not parts or entity.num("SILENCED"):
                return False
            trigger, payload = parts
            return key in ({"RUSH"} if "突袭" in trigger else set()) | (
                {"DEATHRATTLE"} if "亡语" in trigger else set()) | (
                {"BATTLECRY"} if "战吼" in trigger else set()) | (
                {"OUTCAST"} if "流放" in trigger else set()) | (
                {"DISCOVER"} if "发现" in payload else set())
        return not entity.num("SILENCED") and key in self.card(entity).get("mechanics", [])

    @staticmethod
    def cost(entity: Entity) -> int:
        return max(0, entity.num("COST"))

    @staticmethod
    def mana(state: GameState) -> int:
        player = state.entities.get(state.players.get(state.local_id, 0))
        if not player:
            return 0
        return max(0, player.num("RESOURCES") + player.num("TEMP_RESOURCES") -
                   player.num("RESOURCES_USED") - player.num("OVERLOAD_LOCKED"))

    @staticmethod
    def hero(state, owner):
        heroes = state.group(owner, "PLAY", "HERO")
        return heroes[0] if heroes else None

    @staticmethod
    def weapon(state, owner):
        weapons = state.group(owner, "PLAY", "WEAPON")
        return weapons[0] if weapons else None

    @staticmethod
    def dormant(entity):
        return any(entity.num(k) for k in ("DORMANT", "DORMANT_VISUAL", "DORMANT_TURNS_REMAINING"))

    def board(self, state, owner):
        return [e for e in state.group(owner, "PLAY", "MINION") if not self.dormant(e)]

    @staticmethod
    def effective_health(entity):
        return max(0, entity.health) + entity.num("ARMOR")

    def minion_value(self, entity):
        value = 1.5 + 1.45 * entity.num("ATK") + 0.75 * max(0, entity.health) / self.damage_multiplier(entity)
        if entity.num("ASSEMBLED_MINION") and self._assembled_parts(entity) is None:
            return value  # Unknown hybrid: no donor or stale base-effect credit.
        value += 2.5 * self.mechanic(entity, "DIVINE_SHIELD")
        value += 1.8 * self.mechanic(entity, "TAUNT")
        value += 2.0 * self.mechanic(entity, "LIFESTEAL")
        value += 2.5 * self.mechanic(entity, "POISONOUS")
        value += 1.5 * self.mechanic(entity, "DEATHRATTLE")
        value += 2.0 * self.mechanic(entity, "TRIGGER_VISUAL")
        return value

    def spell_power(self, state):
        return sum(e.num("SPELLPOWER") for e in self.board(state, state.local_id))

    @staticmethod
    def _healing_reversed(state, owner=None):
        # The PLAYER tag is authoritative. The hero's hint and the presence of
        # a Kvaldir/enchantment do not establish that its next heal is unspent.
        player = state.entities.get(state.players.get(state.local_id if owner is None else owner, 0))
        return bool(player and player.num("HEALING_DOES_DAMAGE") > 0)

    def _reversed_attack_healing(self, source, state):
        if not self._healing_reversed(state, source.controller):
            return False
        effects = [source]
        if source.kind == "HERO":
            weapon = self.weapon(state, source.controller)
            if weapon:
                effects.append(weapon)
        # Even a possible on-attack Lifesteal grant or unknown healing amount
        # is outside the combat planner while this one-shot conversion is live.
        return any(self.mechanic(e, "LIFESTEAL") or (not e.num("SILENCED") and
                   ("吸血" in self.text(e) or re.search(r"(?:攻击|伤害|受伤)[^。]*(?:恢复|治疗)", self.text(e))))
                   for e in effects)

    def _converted_heal_value(self, source, target, state):
        text = re.sub(r"\s+", "", self.text(source))
        match = re.fullmatch(r"(?:英雄技能|战吼[：:]?)?恢复(\d+)点生命值[。！!]?", text)
        if not match or (source.kind == "SPELL" and self.spell_power(state)):
            return -1000, "治疗转伤的复杂效果或增幅未核实，保留资源"
        amount = int(match[1])
        if target.controller == state.local_id:
            return -1000, "本方下一次治疗会造成伤害，拒绝治疗友方"
        if target.controller != 3-state.local_id or self.mechanic(target, "IMMUNE"):
            return -1000, "治疗转伤目标不适用或免疫"
        if self.mechanic(target, "DIVINE_SHIELD"):
            return 2.0 if amount > 0 else 0, "下一次治疗转为伤害，仅计破盾"
        damage = amount * self.damage_multiplier(target)
        if target.kind == "HERO":
            if damage >= self.effective_health(target):
                return 1500, "一次治疗转伤可击败敌方英雄，执行后等待真实状态更新"
            return damage * (3 if self.effective_health(target) <= 12 else 1.2), "一次治疗转伤攻击敌方英雄"
        if target.kind == "MINION":
            if damage >= target.health:
                return self._kill_value(target, state)-max(0, damage-target.health)*.5, "一次治疗转伤移除敌方随从"
            return min(damage, target.health)*.6, "一次治疗转伤削减敌方随从生命"
        return -1000, "治疗转伤目标类型尚未支持"

    def damage_multiplier(self, entity):
        # Current CardID and SILENCED are authoritative live fields. No generic
        # incoming-damage multiplier tag has been verified for TIME_060, so do
        # not guess from unrelated script-data integers or MULTIPLY_HERO_DAMAGE.
        return 2 if not entity.num("SILENCED") and "受到的所有伤害翻倍" in self.text(entity) else 1

    def incoming_damage(self, entity, amount):
        if self.mechanic(entity, "IMMUNE") or self.mechanic(entity, "DIVINE_SHIELD"):
            return 0
        return amount * self.damage_multiplier(entity)

    def _bottled_shadow_damage(self, entity, state):
        # WW_393t's live alternate-text counter was verified against two
        # actual ten-damage parents (10-7=3, 10-5=5) and a copied token.
        # Nonzero spellpower is deliberately unsupported until its interaction
        # with this stored counter is verified; never add it a second time.
        if (entity.card_id != "WW_393t" or entity.kind != "SPELL"
                or entity.zone != "HAND" or entity.controller != state.local_id
                or entity.tags.get("USE_ALTERNATE_CARD_TEXT") != "1"
                or self.spell_power(state) != 0):
            return 0
        raw = entity.tags.get("TAG_SCRIPT_DATA_NUM_1")
        if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", raw):
            return 0
        value = int(raw)
        return value if value <= 2147483647 else 0

    def damage(self, entity, state):
        if entity.card_id == "FIR_902":
            return 0  # Damage resolves next turn when the Sigil triggers.
        if entity.card_id == "TIME_019":
            return 3 if not entity.num("SILENCED") and paladin.manifest_active(entity, state) else 0
        if entity.card_id == "WW_393t":
            return self._bottled_shadow_damage(entity, state)
        if entity.num("ASSEMBLED_MINION"):
            parts = self._assembled_parts(entity)
            return (1 if parts and not entity.num("SILENCED") and entity.zone == "HAND"
                    and parts[1] == "对所有敌方随从造成1点伤害。"
                    and self._assembly_immediate(entity, state, parts) else 0)
        text = self.text(entity)
        if "下个回合" in text or (entity.kind == "MINION" and "战吼" not in text):
            # Passive adjacency/attack triggers are not damage dealt by playing
            # this card now; do not use them as immediate portal removal.
            return 0
        match = re.search(r"造成\s*(\d+)\s*点伤害", text)
        if not match:
            return 0
        return int(match[1]) + (self.spell_power(state) if entity.kind == "SPELL" else 0)

    def _ready_hero(self, state):
        hero = self.hero(state, state.local_id)
        return hero and not hero.num("FROZEN") and not hero.num("CANT_ATTACK") and (
            hero.num("NUM_ATTACKS_THIS_TURN") < (2 if self.mechanic(hero, "WINDFURY") else 1))

    def _replaces_face_damage(self, source, target):
        return self.tactics is not None and wild_tactics.face_attack_replaced(self, source, target)

    def _lethal_threat(self, state, without_taunt=0):
        hero = self.hero(state, state.local_id)
        if not hero:
            return False
        enemy = 3 - state.local_id
        incoming = sum(e.num("ATK") * (2 if self.mechanic(e, "WINDFURY") else 1)
                       for e in self.board(state, enemy) if not e.num("FROZEN")
                       and not self._replaces_face_damage(e, hero)
                       and (e.num("SILENCED") or "无法攻击" not in self.text(e)))
        attacker = self.hero(state, enemy)
        weapon = self.weapon(state, enemy)
        if attacker and not attacker.num("FROZEN"):
            incoming += max(attacker.num("ATK"), weapon.num("ATK") if weapon else 0) * (
                2 if self.mechanic(attacker, "WINDFURY") or weapon and self.mechanic(weapon, "WINDFURY") else 1)
        own_taunts = sum(e.health / self.damage_multiplier(e) for e in self.board(state, state.local_id)
                         if e.id != without_taunt and self.mechanic(e, "TAUNT"))
        return incoming >= self.effective_health(hero) + own_taunts - 3

    def _draw_value(self, state, number, freed=1, *, targeted=False):
        hand = state.group(state.local_id, "HAND")
        room = max(0, 10 - len(hand) + freed)
        drawn = min(number, room)
        value = drawn * (4.5 if len(hand) <= 4 else 2.7) - max(0, number - room) * 7
        # Only estimate fatigue if a real deck was observed (synthetic/unit states
        # without deck entities must not be mistaken for an empty library).
        if not targeted and state.local_id in state.opening_deck_entities:
            available = len(state.group(state.local_id, "DECK"))
            if number > available:
                player = state.entity(state.players.get(state.local_id, 0))
                fatigue = sum(player.num("FATIGUE") + step for step in range(1, number - available + 1))
                value -= fatigue * (3 if self._lethal_threat(state) else 1.5)
        return value

    def _kill_value(self, entity, state):
        value = self.minion_value(entity)
        if (self.opponent_guide and self.opponent_guide.study and entity.controller != state.local_id
                and not entity.num("SILENCED") and entity.card_id in self.opponent_guide.study.engines.split()):
            value += 5
        if entity.card_id in PORTAL_DEMONS and entity.controller != state.local_id:
            reward = 12 if entity.card_id == "TIME_020t5t" else 7 + self._draw_value(state, 1, 0)
            # Quest progress cannot compensate for allowing the opposing board to
            # kill our hero next turn. In danger, value its attack removal first.
            value += reward * (.2 if self._lethal_threat(state) else 1)
        return value

    def _hero_buff(self, entity):
        text = self.text(entity)
        if (entity.kind == "HERO_POWER" or "你的英雄" in text) and "攻击力" in text:
            match = re.search(r"\+\s*(\d+)\s*攻击力", text)
            return int(match[1]) if match else 0
        return 0

    def _buff_value(self, entity, state):
        hero = self.hero(state, state.local_id)
        amount = self._hero_buff(entity)
        if not hero or not amount or not self._ready_hero(state):
            return -30, "本回合英雄无法攻击，保留加攻资源"
        enemy = self.hero(state, 3 - state.local_id)
        # This is a potential attack after gaining attack, not a fabricated
        # future Option. A zero-attack hero need not have current legal targets.
        attackable = [e for e in self.board(state, 3 - state.local_id) if e.health > 0 and not
                      (self.mechanic(e, "STEALTH") or self.mechanic(e, "IMMUNE"))]
        ignore_taunt = any(e.card_id in ("CORE_BT_187", "BT_187") and not e.num("SILENCED")
                           and e.health > 0 for e in self.board(state, state.local_id))
        taunts = [] if ignore_taunt else [e for e in attackable if self.mechanic(e, "TAUNT")]
        if (enemy and not taunts and not any(self.mechanic(enemy, key)
                for key in ("STEALTH", "IMMUNE", "DIVINE_SHIELD"))
                and hero.num("ATK") + amount >= self.effective_health(enemy)):
            return 1200, "先为英雄加攻，形成斩杀"
        kills = [e for e in (taunts or attackable)
                 if self.incoming_damage(e, hero.num("ATK")) < e.health <= self.incoming_damage(e, hero.num("ATK") + amount)
                 and not self.mechanic(e, "DIVINE_SHIELD")
                 and e.num("ATK") < self.effective_health(hero)]
        if kills:
            return 13 + max(self._kill_value(e, state) for e in kills) * 0.45, "先加攻，以英雄完成有收益的解场"
        if entity.kind == "HERO_POWER":
            # Prefer developing cards first; retain the last mana for one extra attack.
            return 5.5 if not taunts else 1.0, "英雄尚未攻击，利用剩余法力提高本回合伤害"
        if self._lethal_threat(state) and not kills:
            return -5, "当前优先解场而非单纯增加打脸伤害"
        return 6 + amount * (1.5 if enemy and enemy.health <= 14 else 0.55), "英雄挥刀前增加攻击力"

    def _aoe_value(self, entity, state):
        amount = self.damage(entity, state)
        if not amount:
            return -20, "未识别群体伤害数值"
        text = self.text(entity)
        enemies = [e for e in self.board(state, 3 - state.local_id) if not self.mechanic(e, "IMMUNE")]
        symmetric = bool(re.search(r"所有(?:其他)?(?:随从|角色)", text)) and "敌方" not in text
        friends = [e for e in self.board(state, state.local_id) if not self.mechanic(e, "IMMUNE")] if symmetric else []
        enemy_dead = [e for e in enemies if e.health <= self.incoming_damage(e, amount)]
        own_dead = [e for e in friends if e.health <= self.incoming_damage(e, amount)]
        value = sum(self._kill_value(e, state) for e in enemy_dead)
        value += sum(1.4 if self.mechanic(e, "DIVINE_SHIELD") else min(self.incoming_damage(e, amount), e.health) * .6
                     for e in enemies if e not in enemy_dead)
        value -= sum(self.minion_value(e) for e in own_dead) * 1.1
        value -= sum(min(self.incoming_damage(e, amount), e.health) * .4 for e in friends if e not in own_dead)
        # Preserve attacks before sacrificing a ready one-health token to our own AOE.
        ready_ids = {o.entity_id for o in state.options if o.legal and o.targets}
        value -= sum(12 + e.num("ATK") * 2 for e in own_dead if e.id in ready_ids)
        if entity.card_id == "CATA_526" or "每有一个随从死亡" in text:
            value += self._draw_value(state, len(enemy_dead) + len(own_dead))
        if self._lethal_threat(state):
            value += sum(e.num("ATK") for e in enemy_dead) * 1.7
        if "角色" in text or "对所有敌人造成" in text:
            opponent = self.hero(state, 3 - state.local_id)
            own = self.hero(state, state.local_id)
            if symmetric and own and not self.mechanic(own, "IMMUNE"):
                if self.incoming_damage(own, amount) >= self.effective_health(own):
                    return -1000, "群体伤害会同时杀死己方英雄，不能当作安全斩杀"
                value -= amount * (3 if self._lethal_threat(state) else .8)
            if opponent and not self.mechanic(opponent, "IMMUNE"):
                dealt = self.incoming_damage(opponent, amount)
                if dealt >= self.effective_health(opponent):
                    return 1500, "群体伤害可斩杀敌方英雄且己方能够存活"
                value += dealt * 1.2
        return value - 3, f"群体伤害 {amount}：预计清除敌方 {len(enemy_dead)}、己方 {len(own_dead)} 个随从"

    def _equality_value(self, source, state):
        enemies = self.board(state, 3 - state.local_id)
        friends = self.board(state, state.local_id)
        own_loss = sum(max(0, e.health - 1) for e in friends)
        options = [state.entity(o.entity_id) for o in state.options
                   if o.entity_id and o.legal and not o.subs and not o.has_targets]
        sweepers = [e for e in options if e.controller == state.local_id and e.zone == "HAND"
                    and e.card_id in ("CORE_CS2_093", "CS2_093", "BE_153")
                    and self.cost(e) + self.cost(source) <= self.mana(state)]
        if sweepers:
            sweep = min(sweepers, key=self.cost)
            extra_kills = [e for e in enemies if self.incoming_damage(e, self.damage(sweep, state)) > 0
                           and e.health > self.incoming_damage(e, self.damage(sweep, state))]
            if extra_kills:
                value = sum(self._kill_value(e, state) for e in extra_kills) - own_loss - 3
                return value, f"生而平等后可接{sweep.name}，额外处理{len(extra_kills)}个高血随从，计入己方生命损失"
        return -8, "保留生而平等，等待能衔接的清场或交换"

    def _direct_burn(self, source, state):
        """Damage to the selected enemy hero from the verified direct clause."""
        text = self.text(source)
        if source.kind == "HERO_POWER":
            if source.card_id in ("HERO_05bp", "HERO_05bp2", "HERO_08bp", "HERO_08bp2"):
                return self.damage(source, state)
            return 0
        if source.kind != "SPELL":
            return 0
        pure = re.fullmatch(r"(?:对一个(?:敌方角色|角色|敌人))?造成\s*\d+\s*点伤害(?:，并使其冻结)?[。！!]?", text)
        if pure or source.card_id in ("CATA_485", "TIME_855", "TIME_702"):
            return self.damage(source, state)
        return 0

    def _face_damage_plan(self, state, candidates):
        """Combine currently legal face damage with a shared mana budget.

        Each entity contributes at most once, even for Windfury. Re-evaluate
        after every action. Unknown reactions cannot certify a multi-step line.
        """
        me = state.local_id
        enemy = self.hero(state, 3 - me)
        if (not enemy or self.mechanic(enemy, "IMMUNE") or self.mechanic(enemy, "DIVINE_SHIELD")
                or state.group(3 - me, "SECRET") or self.weapon(state, 3 - me)):
            return None
        health = self.effective_health(enemy)
        if health <= 0 or any(a.score >= 1000 for a in candidates):
            return None
        options = []
        seen = set()
        for action in candidates:
            source = state.entity(action.source)
            steady_shot = source.card_id in ("HERO_05bp", "HERO_05bp2") and action.kind == "hero_power" and not action.target
            board_sweep = (not action.target and action.kind == "play" and not self.board(state, 3 - me)
                           and source.card_id in ("CORE_CS2_093", "CS2_093", "TIME_019"))
            if ((action.target != enemy.id and not steady_shot and not board_sweep) or source.id in seen or action.sub_index >= 0):
                continue
            if action.kind == "attack":
                if self._replaces_face_damage(source, enemy):
                    continue
                if source.kind == "HERO" and self.weapon(state, me):
                    continue
                damage, cost = source.num("ATK"), 0
            elif action.kind in ("play", "hero_power"):
                if source.card_id in ("CATA_485", "TIME_855") and self.board(state, 3 - me):
                    continue  # A secondary hit may change subsequent damage or targets.
                damage = self.damage(source, state) if board_sweep else self._direct_burn(source, state)
                cost = self.cost(source)
                if source.num("HEALTH_COST_INSTEAD") or source.num("COSTS_HEALTH"):
                    continue
            else:
                continue
            if damage > 0 and cost <= self.mana(state):
                options.append((action, self.incoming_damage(enemy, damage), cost))
                seen.add(source.id)
        if len(options) < 2 or sum(d for _, d, _ in options) < health:
            return None
        for unit in self.board(state, me) + self.board(state, 3 - me):
            if (any(self.mechanic(unit, key) for key in ("TRIGGER_VISUAL", "SPELLBURST", "AURA", "FORGETFUL"))
                    or (not unit.num("SILENCED") and re.search(r"每当|每次|改为|攻击后|攻击时|法术[^。]*后|伤害[^。]*时", self.text(unit)))):
                return None
        # For each exact mana cost retain the greatest damage possible from
        # already visited entities. A fresh frontier prevents reusing a card.
        lines = {0: (0, ())}
        for action, damage, cost in sorted(options, key=lambda item: item[2]):
            for spent, (previous, path) in list(lines.items()):
                total = spent + cost
                if total > self.mana(state):
                    continue
                amount, sequence = previous + damage, path + (action,)
                best_damage, best_path = lines.get(total, (-1, ()))
                if min(amount, health) > min(best_damage, health) or (
                        amount >= health and best_damage >= health and len(sequence) < len(best_path)):
                    lines[total] = amount, sequence
        for spent, (amount, path) in sorted(lines.items()):
            if amount >= health:
                return path[0], f"组合斩杀：{spent}费合计{amount}点可见伤害，对方有效生命{health}；执行首步后重算"
        return None

    def _sylvanas_battlecry_value(self, state):
        """TIME_609: enemy-only two-damage waves, backed by real play history."""
        played = getattr(state, "played_card_ids", {}).get(state.local_id, set())
        repeats = 1 + len(set(played) & {"TIME_609t1", "TIME_609t2"})
        enemies = self.board(state, 3-state.local_id)
        hero = self.hero(state, 3-state.local_id)
        targets = enemies + ([hero] if hero else [])
        health = {e.id: self.effective_health(e) for e in targets}
        shields = {e.id for e in targets if self.mechanic(e, "DIVINE_SHIELD")}
        shield_broken = set()
        uncertain = False
        resolved = 0
        for _ in range(repeats):
            hit = []
            died = []
            for target in targets:
                if health[target.id] <= 0 or self.mechanic(target, "IMMUNE"):
                    continue
                if target.id in shields:
                    shields.remove(target.id)
                    shield_broken.add(target.id)
                    continue
                health[target.id] -= 2 * self.damage_multiplier(target)
                hit.append(target)
                if health[target.id] <= 0 and target.kind == "MINION":
                    died.append(target)
            resolved += 1
            # A deathrattle, reborn or reactive effect can change later targets
            # or heal the hero. Never pre-spend later waves across that boundary.
            # WW_041's observed deathrattle only adds a barrel to its owner's
            # deck bottom; it does not alter this damage wave's board or hero.
            uncertain = any(self.mechanic(e, "REBORN") or
                            (self.mechanic(e, "DEATHRATTLE") and e.card_id != "WW_041") for e in died)
            uncertain |= any(not e.num("SILENCED") and re.search(r"受到.{0,10}伤害.{0,5}(?:时|后)", self.text(e)) for e in hit)
            if hit or died:
                uncertain |= any(not e.num("SILENCED") and self.mechanic(e, "TRIGGER_VISUAL")
                                 and re.search(r"伤害|受伤|死亡", self.text(e))
                                 for e in self.board(state, 1) + self.board(state, 2))
            if uncertain:
                break
        killed = [e for e in enemies if health[e.id] <= 0]
        value = sum(self._kill_value(e, state) for e in killed)
        value += sum(min(self.effective_health(e)-health[e.id], e.health) * .6
                     + (1.4 if e.id in shield_broken else 0)
                     for e in enemies if e not in killed)
        if self._lethal_threat(state):
            value += sum(e.num("ATK") for e in killed) * 1.7
        if hero:
            value += min(self.effective_health(hero), self.effective_health(hero)-health[hero.id]) * 1.2
            if health[hero.id] <= 0 and not uncertain:
                return 1500, f"已确认打出{repeats-1}位其他姐妹，{repeats}次敌方全体2伤可斩杀"
        reason = f"已确认打出{repeats-1}位其他姐妹，评估{resolved}/{repeats}次敌方全体2伤（含英雄）"
        if uncertain:
            reason += "；遇到未知死亡或受伤触发，不预支后续伤害或斩杀"
        return value - 3, reason

    def _target_value(self, source, target, state):
        text = self.text(source)
        enemy = target.controller != state.local_id
        if self.tactics and not source.num("SILENCED") and not source.num("ASSEMBLED_MINION"):
            special = self.tactics.target_value(self, source, target, state)
            if special is not None:
                return special
        if source.card_id == "CATA_200":
            if enemy or target.zone != "HAND" or target.id == source.id or not target.card_id:
                return -100, "眼线只能将另一张己方手牌变为幸运币"
            if self.is_deck_core(target.card_id) or self.mechanic(target, "QUEST") or self.card(target).get("rarity") == "LEGENDARY":
                return -40, "保留核心组件"
            copies = sum(e.card_id == target.card_id for e in state.group(state.local_id, "HAND"))
            value = 2 if copies > 1 else -2
            if self.cost(target) <= self.mana(state) - self.cost(source):
                value -= 3
            return value, "将冗余或暂时用不到的手牌转为幸运币"
        if self._healing_reversed(state) and "恢复" in text:
            return self._converted_heal_value(source, target, state)
        if "移回" in text and "手牌" in text:
            bounce = re.fullmatch(r"(?:战吼[：:])?将一个友方随从移回(?:你的)?手牌[，,](?:并)?使其获得"
                                  r"\+(\d+)/\+(\d+)[。！!]?", re.sub(r"\s+", "", text))
            if not bounce:
                return -1000, "回手效果的条件或额外效果未核实，不当作场上增益"
            return self._bounce_buff_value(source, target, state, int(bounce[1]), int(bounce[2]))
        if source.card_id == "TTN_927":
            name = self.card(target).get("name", target.name)
            if (enemy or target.zone != "PLAY" or target.kind != "MINION" or self.dormant(target)
                    or "树人" not in name):
                return -100, "护园森灵只能变形合法己方树人，不能移除敌人"
            if self.mechanic(target, "DEATHRATTLE") or self.mechanic(target, "REBORN"):
                return -100, "变形会移除原有亡语或复生，不预支未知收益"
            # A fresh 5/5 Taunt replaces this body; it is not an extra minion.
            transformed = 1.5 + 1.45 * 5 + .75 * 5 + 1.8
            value = transformed - self.minion_value(target)
            if self._lethal_threat(state) and not self.mechanic(target, "TAUNT"):
                value += 8
            return value, "按5/5嘲讽替换当前友方树人的净收益评估，不重复计作额外随从"
        if source.card_id == "TTN_754":
            if enemy or target.zone != "PLAY" or target.kind != "MINION" or target.id == source.id or self.dormant(target):
                return -100, "饥饿的海怪只能选择另一名合法己方随从"
            if self.mechanic(target, "DEATHRATTLE") or self.mechanic(target, "REBORN"):
                return -100, "不预支未知亡语或复生的献祭收益"
            if (target.num("DAMAGE") == 0 and target.health > source.num("HEALTH")
                    and target.num("ATK") >= source.num("ATK")):
                return -100, "保留比海怪更强的健康场面，避免为延迟复制损失节奏"
            current = self.minion_value(target)
            # A returned copy has no damage, but only arrives if the Kraken's
            # deathrattle resolves. Credit a conservative fraction of that body.
            restored = current + target.num("DAMAGE") * .75 / self.damage_multiplier(target)
            value = -current + restored * .35
            ready = any(o.entity_id == target.id and o.legal and o.targets for o in state.options)
            threatened_after_attack = target.num("NUM_ATTACKS_THIS_TURN") > 0 and target.num("DAMAGE") > 0 and any(
                e.num("ATK") >= target.health and not e.num("FROZEN") and not e.num("CANT_ATTACK")
                for e in self.board(state, 3-state.local_id))
            if threatened_after_attack:
                # The attack has already been used and an existing enemy can
                # remove this wounded body next turn; preserving a copy matters.
                value += current * .5
            if ready:
                value -= 12 + target.num("ATK") * 2
            if self.mechanic(target, "TAUNT") and self._lethal_threat(state, without_taunt=target.id):
                value -= 8 + target.health
            if target.num("JUST_PLAYED"):
                value -= 2
            return value, "扣除献祭的当前场面与未用攻击，优先保护已攻击的受伤随从，返场仅作延迟收益"
        if source.card_id == "BE_201":
            if target.controller != 3-state.local_id or target.zone != "PLAY" or target.kind not in ("HERO", "MINION"):
                return -100, "冰冷恶兆只选择合法敌方角色"
            if target.num("FROZEN") or target.num("CANT_BE_FROZEN"):
                return 0, "目标已经冻结或无法冻结，不重复计算冻结收益"
            attack = target.num("ATK")
            if attack <= 0 or target.num("CANT_ATTACK"):
                return 0, "目标没有可用攻击，不计算冻结的伤害预防收益"
            value = attack * .8
            if self._lethal_threat(state):
                value += attack * 1.7
            return value, "冻结当前有攻击力的敌方威胁，为下一回合争取时间"
        if self._returns_hand_to_deck(source):
            if enemy or target.zone != "HAND" or target.id == source.id:
                return -100, "洗回效果只能选择另一张己方手牌"
            if target.card_id in PORTALS | {"TIME_020", "TIME_020t1"}:
                return -100, "保留传送门、专用斧与布洛克斯加终结资源"
            hand = state.group(state.local_id, "HAND")
            copies = sum(e.card_id == target.card_id for e in hand if e.id != source.id)
            # Account for losing access to a card now; reducing its future cost
            # is not equivalent to drawing a replacement immediately.
            value = -(4.5 if len(hand) <= 3 else 2.7)
            value += min(4, max(0, self.cost(target) - self.mana(state)) * .8)
            if copies > 1:
                value += 3
            remaining = max(0, self.mana(state) - self.cost(source))
            if self.cost(target) <= remaining:
                value -= 5
            # Keep the sole playable body for next turn when a less useful
            # alternative can be returned instead.
            player = state.entity(state.players.get(state.local_id, 0))
            next_mana = min(10, player.num("RESOURCES") + 1)
            next_curve = [e for e in hand if e.id != source.id and e.kind == "MINION"
                          and self.cost(e) <= next_mana]
            if len(next_curve) == 1 and next_curve[0].id == target.id:
                value -= 3
            return value, "洗回冗余或暂时无法使用的手牌，保留关键资源与可衔接的费用曲线"
        damage = self.damage(source, state)
        if damage:
            if not enemy:
                return -100, "避免伤害友方目标"
            conditional, conditional_reason = self._surviving_hit_self_buff(source, target, state)
            if self.mechanic(target, "IMMUNE"):
                if conditional:
                    return conditional, "目标免疫，实际伤害为0；" + conditional_reason
                return -100, "目标免疫伤害"
            damage *= self.damage_multiplier(target)
            if target.kind == "HERO":
                if self.mechanic(target, "DIVINE_SHIELD"):
                    return 1.0, "敌方英雄有圣盾，本次伤害只能破盾"
                if damage >= self.effective_health(target):
                    return 1500, "法术直接斩杀"
                if (source.kind == "SPELL" and self._direct_burn(source, state)
                        and (self.style or state.game_type in ("GT_ARENA", "GT_RANKED", "GT_CASUAL"))):
                    hp_left = self.effective_health(target) - damage
                    board_attack = sum(e.num("ATK") for e in self.board(state, state.local_id)
                                       if not e.num("FROZEN") and not e.num("CANT_ATTACK"))
                    if hp_left > max(5, board_attack) or self._lethal_threat(state):
                        return -12 - damage, "直伤尚未形成终结威胁，保留用于解场或组合斩杀"
                return damage * (3 if self.effective_health(target) <= 12 else 1.2), "将伤害用于压低敌方英雄生命"
            if self.mechanic(target, "DIVINE_SHIELD"):
                return 2.0 + conditional, "用低成本伤害破除圣盾" + ("；" + conditional_reason if conditional else "")
            if target.health <= damage:
                value = self._kill_value(target, state) - max(0, damage - target.health) * .5
                if source.card_id == "JAIL_891":
                    value += self._draw_value(state, 1)
                return value, "消灭敌方随从并获得后续资源" if source.card_id == "JAIL_891" else "用法术完成解场"
            return min(damage, target.health) * .6 + conditional, ("削减敌方随从生命以便后续交换"
                    + ("；" + conditional_reason if conditional else ""))
        if "消灭" in text or "变形" in text:
            return (self._kill_value(target, state) if enemy and target.kind == "MINION" else -100,
                    "优先移除高威胁敌方随从")
        if "沉默" in text:
            if not enemy or target.kind != "MINION":
                return -100, "避免沉默己方的有益效果"
            effects = sum(self.mechanic(target, key) for key in
                          ("TAUNT", "DIVINE_SHIELD", "LIFESTEAL", "DEATHRATTLE", "AURA", "TRIGGER_VISUAL", "POISONOUS"))
            return effects * 4 - 2, "沉默敌方的嘲讽、持续收益或亡语"
        heal = re.search(r"恢复\s*(\d+)\s*点生命", text)
        if heal:
            if enemy:
                return -100, "不为敌方恢复生命"
            missing = target.num("DAMAGE")
            restored = min(missing, int(heal[1]))
            return restored * (2.5 if target.kind == "HERO" and self._lethal_threat(state) else 1.2), "治疗受伤的友方目标"
        positive_buff = re.search(r"获得\s*\+\d+\s*/\s*\+?\d+|获得[^。；]*(?:嘲讽|圣盾|风怒|吸血|突袭|冲锋)", text)
        if positive_buff:
            if enemy:
                return -80, "不向敌方施放未知增益"
            if target.kind != "MINION":
                return 0, "友方增益"
            ready = any(o.entity_id == target.id and o.legal for o in state.options)
            return 4 + target.health * .4 + 3 * ready + 2 * self.mechanic(target, "DIVINE_SHIELD"), "增益能立即行动且能存活的友方随从"
        # Unknown targeted effects are not guessed: prevent destructive friendly/enemy flips.
        return -100, "未知目标效果，保留卡牌"

    def _surviving_hit_self_buff(self, source, target, state):
        """BE_994's complete known survival clause, as a heuristic only."""
        if (source.kind != "MINION" or source.zone != "HAND" or source.controller != state.local_id
                or source.num("SILENCED") or source.health <= 0 or target.kind != "MINION"
                or target.zone != "PLAY" or target.health <= 0 or self.dormant(target)):
            return 0, ""
        match = re.fullmatch(r"战吼[：:]对一个随从造成([1-9][0-9]*)点伤害。"
                             r"如果该随从依然存活[，,]本随从获得\+\1生命值和嘲讽[。]?",
                             re.sub(r"\s+", "", self.text(source)))
        if not match:
            return 0, ""
        amount = int(match[1])
        if target.health <= self.incoming_damage(target, amount):
            return 0, ""  # Reborn is a replacement body, not this target surviving.
        body = Entity(source.id, source.card_id, source.name, dict(source.tags))
        body.tags.update(HEALTH=str(source.num("HEALTH") + amount), TAUNT="1")
        # The ordinary deployment already credited the original live body.
        # Add only the stat difference and the same existing Taunt threat bonus.
        value = (self.minion_value(body) - self.minion_value(source)) * .75
        if not self.mechanic(source, "TAUNT") and self._lethal_threat(state):
            value += 12
        return value, (f"目标承受伤害后仍存活，自身获得+{amount}生命值和嘲讽；"
                       "仅计已知增益，不保证未知触发后的生存")

    def _bounce_buff_value(self, source, target, state, attack_buff, health_buff):
        if (target.controller != state.local_id or target.kind != "MINION" or target.zone != "PLAY"
                or target.id == source.id or target.health <= 0 or self.dormant(target)):
            return -1000, "回手增益只能选择另一个存活的友方随从"
        remaining_hand = len(state.group(state.local_id, "HAND")) - int(source.zone == "HAND")
        if remaining_hand >= 10:
            return -1000, "回手空间不足，不把被销毁的目标当作手牌收益"
        current = self.minion_value(target)
        printed = self.card(target)
        redeploy_cost = max(0, int(printed.get("cost", self.cost(target))))
        # Return removes the current board body and its unspent attack. The
        # +N/+M applies in hand, with future deployment still costing mana.
        # Do not preserve transient board buffs or pre-trigger its battlecry.
        future = 0
        if printed and not target.num("ASSEMBLED_MINION"):
            future = (1.5 + 1.45 * (printed.get("attack", 0) + attack_buff)
                      + .75 * (printed.get("health", 0) + health_buff)) * .35
        value = -current + future - redeploy_cost * .6
        ready = any(o.entity_id == target.id and o.legal and not o.subs and o.targets for o in state.options)
        if ready:
            value -= 12 + target.num("ATK") * 2
        left = max(0, self.mana(state) - self.cost(source))
        if redeploy_cost > left:
            value -= 2
        if self.mechanic(target, "TAUNT") and self._lethal_threat(state, without_taunt=target.id):
            value -= 8 + target.health
        reason = (f"目标先离场回手，+{attack_buff}/+{health_buff}仅作延迟手牌收益；"
                  f"按印刷{redeploy_cost}费计再部署负担，后续以真实费用重算")
        if ready:
            reason += "；保留当前尚未使用的攻击机会"
        return value, reason

    def _lowest_health_damage_value(self, entity, state):
        """WW_405 only: enumerate ties, stop at unmodelled board-changing effects."""
        enemy_hero = self.hero(state, 3 - state.local_id)
        if not enemy_hero:
            return -20, "缺少敌方英雄状态，暂缓分配伤害"
        enemies = self.board(state, 3 - state.local_id) + [enemy_hero]
        hero_index = len(enemies) - 1
        # State entries: current health, armor, divine shield. Fixed modifiers
        # stay on the entities and do not need to be copied for every branch.
        original = tuple((e.health, e.num("ARMOR"), int(self.mechanic(e, "DIVINE_SHIELD"))) for e in enemies)
        states = {original: False}
        under_threat = self._lethal_threat(state)
        damage = self.damage(entity, state)
        truncated = False

        def unsafe_death(e):
            return self.mechanic(e, "REBORN") or (
                self.mechanic(e, "DEATHRATTLE") and e.card_id != "BE_264")

        def value(board):
            result = 0
            for index, (hp, armor, shield) in enumerate(board):
                e = enemies[index]
                if index == hero_index:
                    dealt = original[index][0] + original[index][1] - hp - armor
                    result += max(0, dealt) * (3 if self.effective_health(e) <= 12 else 1.2)
                elif hp <= 0:
                    # An unknown replacement may be stronger than the dead
                    # body; do not credit it as having removed that threat.
                    if not unsafe_death(e):
                        result += self._kill_value(e, state)
                        if under_threat:
                            result += e.num("ATK") * 1.7
                else:
                    result += max(0, original[index][0] - hp) * .6
                if original[index][2] and not shield:
                    result += 1.4
            return result - 3

        for _ in range(damage):
            expanded = {}
            for board, uncertain in states.items():
                if uncertain or board[hero_index][0] <= 0:
                    expanded[board] = expanded.get(board, False) or uncertain
                    continue
                lowest = min(hp for hp, _, _ in board if hp > 0)
                for index, (hp, armor, shield) in enumerate(board):
                    if hp != lowest or hp <= 0:
                        continue
                    e = enemies[index]
                    changed = list(board)
                    unsure = False
                    if not self.mechanic(e, "IMMUNE"):
                        if shield:
                            changed[index] = (hp, armor, 0)
                        else:
                            hit = self.damage_multiplier(e)
                            changed[index] = (max(0, hp - max(0, hit-armor)), max(0, armor-hit), 0)
                            died = changed[index][0] <= 0
                            # This live-game deathrattle only generates a hand
                            # card. Other deathrattles/reborn may add new lowest
                            # health bodies, so remaining missiles are unknown.
                            unsure = (died and unsafe_death(e)) or (
                                not e.num("SILENCED") and "受到伤害后" in self.text(e))
                    next_board = tuple(changed)
                    expanded[next_board] = expanded.get(next_board, False) or unsure
            states = expanded
            if len(states) > 1024:
                # Keep the partial conservative estimate, not a pruned claim of
                # guaranteed lethal from only the favorable tie branches.
                truncated = True
                break
        if not states:
            return -20, "未能推演最低血伤害分配"
        guaranteed_lethal = not truncated and all(board[hero_index][0] <= 0 and not uncertain
                                                   for board, uncertain in states.items())
        if guaranteed_lethal:
            return 1500, "逐点检查全部最低血并列分配，迅疾连射可确保斩杀"
        worst = min(states, key=value)
        killed = sum(hp <= 0 and not unsafe_death(enemies[index])
                     for index, (hp, _, _) in enumerate(worst) if index != hero_index)
        reason = f"按最低血逐点分配{damage}点伤害，保守预计清除{killed}个敌方随从"
        if truncated or any(states.values()):
            reason += "；遇到未知亡语、复生或受伤触发后不预支剩余伤害"
        return value(worst), reason

    def _returns_hand_to_deck(self, entity):
        return bool(re.search(r"(?:选择|将)[一1]张你的手牌洗入你的牌库", self.text(entity)))

    def _dark_guardian_cost(self, effect, source, state):
        remaining = [e for e in state.group(state.local_id, "HAND") if e.id != source.id]
        if effect.card_id == "DEEP_027a":
            discarded = min(2, len(remaining))
            cost = discarded * (4.5 if len(remaining) <= 3 else 2.7)
            protected = PORTALS | {"TIME_020", "TIME_020t1", "YOG_516"}
            # Discards are not chosen by us. Charge the exposure of known key
            # resources rather than assuming only unwanted cards will disappear.
            if remaining:
                cost += 4 * sum(e.card_id in protected for e in remaining) * discarded / len(remaining)
            return -cost, f"弃牌分支实际损失最多{discarded}张其他手牌，并计关键牌被弃风险"
        if effect.card_id == "DEEP_027b":
            player = state.entity(state.players.get(state.local_id, 0))
            crystals = player.num("RESOURCES")
            cap = max(10, player.num("MAXRESOURCES"), crystals)
            next_before = min(cap, crystals + 1)
            next_after = min(cap, max(0, crystals - 1) + 1)
            cost = (4 + max(0, 8-crystals) * .75) if next_after < next_before else .5
            if any(next_after < self.cost(e) <= next_before for e in remaining):
                cost += 2  # A known next-turn play is delayed, not an imagined draw.
            return -cost, f"摧毁一颗法力水晶，下回合法力上限{next_before}→{next_after}，计入已知费用衔接损失"
        return -100, "未知暗石守卫抉择分支，不猜测代价"

    def _time_claw_discard_cost(self, weapon, state, swings=1):
        """END_016's known highest-current-cost discard, without future draws."""
        if (weapon is None or weapon.card_id != "END_016" or weapon.kind != "WEAPON"
                or weapon.num("SILENCED") or weapon.zone not in ("HAND", "PLAY")):
            return 0, []
        remaining = max(0, weapon.num("DURABILITY", weapon.num("HEALTH")) - weapon.num("DAMAGE"))
        hand = [e for e in state.group(state.local_id, "HAND") if e.id != weapon.id]
        protected = PORTALS | {"TIME_020", "TIME_020t1", "YOG_516"}
        loss, victims = 0, []
        for _ in range(min(max(0, swings), remaining)):
            if not hand:
                break
            highest = max(self.cost(e) for e in hand)
            tied = [e for e in hand if self.cost(e) == highest]
            base = 4.5 if len(hand) <= 3 else 2.7
            # Reuse the existing discard resource scale. A tie never lets us
            # assume the game will spare the known key card.
            victim = max(tied, key=lambda e: (e.card_id in protected, e.id))
            loss += base + 4 * (victim.card_id in protected)
            victims.append(victim)
            hand.remove(victim)
        return loss, victims

    def _play_before_claw_swing(self, state, candidates):
        weapon = self.weapon(state, state.local_id)
        if not weapon or weapon.card_id != "END_016":
            return
        hero = self.hero(state, state.local_id)
        swings = [a for a in candidates if hero and a.source == hero.id and a.kind == "attack"
                  and state.entity(a.target).kind == "HERO" and 0 < a.score < 100]
        if not swings:
            return
        _, victims = self._time_claw_discard_cost(weapon, state)
        if not victims:
            return
        body = victims[0]
        if (body.kind != "MINION" or self.mechanic(body, "BATTLECRY") or self.mechanic(body, "TITAN")
                or self.mechanic(body, "CHARGE") or self.cost(body) > self.mana(state)):
            return
        others = [e for e in state.group(state.local_id, "HAND") if e.id != body.id]
        if any(e.card_id != "WW_331t" or self.cost(e) >= self.cost(body) or self.damage(e, state) > 0 for e in others):
            return
        # Empty hand or only zero-damage Snake Oil after deployment. Save this
        # body while leaving the same attack available on the next option packet.
        for a in candidates:
            if a.kind == "play" and a.source == body.id and not a.target and a.sub_index < 0 and a.score > 0:
                a.score = max(a.score, max(s.score for s in swings) + 1)
                a.reason += "，先保住会被时空之爪弃掉的随从，再考虑挥刀"

    def _play_value(self, entity, state):
        card_id, kind, text = entity.card_id, entity.kind, self.text(entity)
        hand = state.group(state.local_id, "HAND")
        count = len(state.group(state.local_id, "PLAY", "MINION"))
        enemy_board = self.board(state, 3 - state.local_id)
        mana = self.mana(state)
        if self.tactics and not entity.num("SILENCED") and not entity.num("ASSEMBLED_MINION"):
            if self.family in ("pure-paladin", "holy-paladin", "cta-paladin"):
                special = paladin.ladder_play_value(self, entity, state)
                if special is not None:
                    return special
            special = self.tactics.play_value(self, entity, state)
            if special is not None:
                return special
        if self.paladin_deck or ((self.tactics and self.starting_deck is not None or card_id in paladin.BOARD_PLAYS)
                                 and self.hero_class(state, state.local_id) == "PALADIN"):
            special = paladin.play_value(self, entity, state)
            if special is not None:
                return special
        if (self._quest_opener(entity) and (self.is_deck_core(card_id) or self.guide
                and any(self.cards.same_printing(card_id, cid) for cid in self.guide.openers.split()))):
            return 32, f"先挂{entity.name}，让后续行动计入任务"
        if card_id == "END_011":
            return (12 if mana < 7 else 3), "提前部署三回合临时法力，衔接后续费用"
        if card_id == "BE_085":
            return (3 if self._lethal_threat(state) else 13), "现在启动召唤仪式，两回合后才有嘲讽随从"
        if kind == "LOCATION" and card_id in LOCATION_TARGETED:
            board_size = count + len(state.group(state.local_id, "PLAY", "LOCATION"))
            if board_size >= 7:
                return -30, "没有空位部署地标"
            if card_id in ("BE_561", "JAIL_877") and board_size >= 6:
                return -5, "部署地标后将堵住召唤空位"
            return 8 + self.cost(entity), "部署可反复使用的地标，落地后再按合法选项激活"
        if card_id in ("CORE_CS2_093", "CS2_093") and not entity.num("SILENCED"):
            return self._aoe_value(entity, state)
        if card_id in ("CORE_EX1_619", "EX1_619"):
            return self._equality_value(entity, state)
        own_damage = re.search(r"对你的英雄造成\s*(\d+)\s*点伤害", text)
        if own_damage:
            hero = self.hero(state, state.local_id)
            if hero and not self.mechanic(hero, "IMMUNE") and int(own_damage[1]) >= self.effective_health(hero):
                return -1000, "卡牌自伤会直接杀死己方英雄，保留此牌"
        if "COIN" in card_id or entity.name == "幸运币" or card_id in ("CORE_EX1_169", "EX1_169"):
            unlocks = [e for e in hand if e.id != entity.id and self.cost(e) == mana + 1 and
                       (e.kind in ("MINION", "WEAPON") or e.card_id in {"EDR_840", "CATA_528", "JAIL_732", "DINO_136"})]
            if not unlocks or mana >= 10:
                return -30, "没有值得跳费的行动，保留幸运币"
            return 10 + max(self.cost(e) for e in unlocks), "使用幸运币跳费，立即衔接下一张关键牌"
        if card_id in PORTALS:
            if len(state.group(3 - state.local_id, "PLAY", "MINION")) >= 7:
                return -50, "敌方场面已满，避免传送门无法生成目标"
            if self._lethal_threat(state):
                return -8, "当前英雄受威胁，先解场，暂缓为对手增加门户恶魔"
            removal = any(o.legal and o.targets for o in state.options) or any(
                self.damage(e, state) and self.cost(e) <= mana for e in hand if e.id != entity.id)
            if not removal and len(enemy_board) >= 3:
                return -5, "暂时无法处理传送门恶魔，避免增加敌方压力"
            return (16 if removal else 6), "推进阿古斯传送门，准备击杀恶魔并推进布洛克斯加"
        if kind == "WEAPON":
            old = self.weapon(state, state.local_id)
            hero = self.hero(state, state.local_id)
            attack = entity.num("ATK")
            enemy = self.hero(state, 3 - state.local_id)
            taunts = any(self.mechanic(e, "TAUNT") for e in enemy_board)
            new_attack = (hero.num("ATK") if hero else 0) - (old.num("ATK") if old else 0) + attack
            if (hero and enemy and self._ready_hero(state) and not taunts and not self.mechanic(enemy, "STEALTH")
                    and self.incoming_damage(enemy, new_attack) >= self.effective_health(enemy) > 0):
                return 1300, "装备新武器即可斩杀，优先于保留旧武器耐久"
            remaining = max(0, old.num("DURABILITY", old.num("HEALTH")) - old.num("DAMAGE")) if old else 0
            if old and remaining > 0:
                can_swing = bool(hero and self._ready_hero(state))
                if can_swing and hero.num("ATK") > 0:
                    return -12, "先消耗已装备武器的一次攻击，再考虑换武器"
                if old.num("ATK") >= attack and remaining >= 2:
                    return -15, "保留仍有多次使用机会的现有武器"
                loss = old.num("ATK") * remaining * 1.6
            else:
                loss = 0
            value = 8 + attack * 1.8 - loss
            if card_id == "TIME_020t1" and any(e.card_id in PORTAL_DEMONS for e in enemy_board):
                value += 5
            if self._ready_hero(state):
                value += 5
            reason = "装备武器以建立英雄攻击及持续资源收益"
            new_durability = max(0, entity.num("DURABILITY", entity.num("HEALTH")) - entity.num("DAMAGE"))
            discard, victims = self._time_claw_discard_cost(entity, state, new_durability)
            if victims:
                value -= discard
                reason += f"；时空之爪按现有手牌计入最多{len(victims)}次最高费弃牌负担{discard:.1f}，不假设后续攻击免费"
            return value, reason
        if kind == "MINION":
            if count >= 7:
                return -100, "场面已满"
            sleeping = re.match(r"^休眠([1-9][0-9]*)回合[。.]?", text) if not entity.num("SILENCED") else None
            if sleeping:
                # An explicitly dormant deployment has no current attack,
                # Taunt or combat body. Value only its known future live
                # stats; waking effects and random changes are not projected.
                turns = int(sleeping[1])
                future_body = 1.5 + entity.num("ATK") * 1.45 + max(0, entity.health) * .75 / self.damage_multiplier(entity)
                value = (5 + future_body * .75) / (1 + turns)
                return value, (f"入场休眠{turns}回合，仅折算未来{entity.num('ATK')}/{entity.health}身材价值；"
                               "不计即时攻击、嘲讽或站场保护，不预支唤醒效果")
            if entity.num("ASSEMBLED_MINION"):
                parts = self._assembled_parts(entity)
                value = 5 + self.minion_value(entity) * .75
                reason = f"按拼装成品实际{self.cost(entity)}费{entity.num('ATK')}/{entity.health}身材评估"
                if parts is None:
                    return value, reason + "；部件效果未核实，不使用供体或原始卡牌效果"
                reason += "；" + "".join(parts)
                if not entity.num("SILENCED") and self._assembly_immediate(entity, state, parts):
                    if parts[1] == "抽一张牌。":
                        value += self._draw_value(state, 1)
                    elif parts[1] == "发现一张机械牌。":
                        value += 4 if len(hand) < 10 else 0  # Generation, not fatigue-prone drawing.
                    elif parts[1] == "对所有敌方随从造成1点伤害。":
                        aoe, why = self._aoe_value(entity, state)
                        value += aoe
                        reason += "；" + why
                return value, reason
            body = entity
            reason = "建立场面并保持费用曲线"
            self_damage = 0 if entity.num("SILENCED") else battlecry_self_damage(text)
            if self_damage:
                # A supported unconditional battlecry damages this body.
                # Preserve live hand buffs, immunity and shield consumption;
                # never modify the authoritative entity while estimating it.
                body = Entity(entity.id, entity.card_id, entity.name, dict(entity.tags))
                if not self.mechanic(body, "IMMUNE"):
                    if self.mechanic(body, "DIVINE_SHIELD"):
                        body.tags["DIVINE_SHIELD"] = "0"
                    else:
                        body.tags["DAMAGE"] = str(body.num("DAMAGE") + self_damage * self.damage_multiplier(body))
                if body.health <= 0:
                    return -20, "已知战吼自伤后无法存活，不计作留场嘲讽"
                reason = f"战吼自伤{self_damage}后，按实际剩余{body.health}点生命与圣盾状态评估身材"
            value = 5 + self.minion_value(body) * .75
            if card_id == "BE_550" and not entity.num("SILENCED"):
                board_size = count + len(state.group(state.local_id, "PLAY", "LOCATION"))
                copies = max(0, min(2, 6 - board_size))
                value += copies * self.minion_value(body) * .75
                reason = f"坦克战团按空位多召唤{copies}个复制，亡语伤害留待触发后判断"
            if (self.opponent_guide and self.opponent_guide.style == "control" and not enemy_board
                    and count >= 3 and not text and sum(e.num("ATK") for e in self.board(state, state.local_id)) >= 6):
                return -6, f"已有场面能持续施压，对手露出{self.opponent_guide.name}组件，保留下一波随从"
            if self._healing_reversed(state) and self.mechanic(body, "LIFESTEAL"):
                value -= 2.0 * .75  # No positive Lifesteal credit while its next heal is damage.
            if card_id == "TIME_EVENT_301":
                friends = self.board(state, state.local_id)
                victims = friends + enemy_board
                dragons = sum("DRAGON" in (set(self.card(e).get("races", [])) |
                                           {self.card(e).get("race", "")}) for e in hand if e.id != entity.id)
                repeats = min(len(victims), 1 + dragons)
                uncertain = any(self.mechanic(e, "DEATHRATTLE") or self.mechanic(e, "REBORN") for e in victims)
                if uncertain:
                    repeats = min(repeats, 1)  # Unknown death can change the later random pool.
                ready = {o.entity_id for o in state.options if o.legal and o.targets}
                changes = []
                for victim in victims:
                    if victim.controller == state.local_id:
                        loss = self.minion_value(victim) * 1.1
                        if victim.id in ready:
                            loss += 12 + victim.num("ATK") * 2
                        if self._lethal_threat(state) and self.mechanic(victim, "TAUNT"):
                            loss += 10
                        changes.append(-loss)
                    else:
                        changes.append(0 if self.mechanic(victim, "DEATHRATTLE") or self.mechanic(victim, "REBORN")
                                       else self.minion_value(victim))
                value += sum(sorted(changes)[:repeats])
                return min(300, value), "随机消灭包含己方，按最不利可见损失及未用攻击评估；未知亡语后不预支重复清场"
            if card_id == "BE_150":
                reason += "；发现牌置于牌库顶，不当作立即抽牌或新增手牌"
            if card_id == "TIME_609":
                aoe, why = self._sylvanas_battlecry_value(state)
                value += aoe
                reason += "；" + why
            if "战吼" in text and re.search(r"对所有(?:其他)?(?:敌方)?(?:随从|角色)", text) and "伤害" in text:
                aoe, why = self._aoe_value(entity, state)
                if aoe <= -1000:
                    return aoe, why
                value += aoe
                reason += "；战吼" + why
            # Only unconditional battlecry draws are immediate. Conditional and
            # deathrattle resources must not be treated as guaranteed card draw.
            draw = re.search(r"战吼[：:]?抽([一两二三四\d]+)张牌", text)
            if draw:
                count_drawn = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4}.get(draw[1], int(draw[1]) if draw[1].isdigit() else 1)
                value += self._draw_value(state, count_drawn)
                reason += "；计算战吼抽牌与爆牌空间"
            if own_damage:
                value -= int(own_damage[1]) * (3 if self._lethal_threat(state) else .7)
            if self.mechanic(entity, "RUSH") and enemy_board:
                # A low-health body behind Taunt is not an immediate Rush kill.
                # Stealth/immune enemies cannot be attacked and do not impose
                # Taunt's restriction; an active friendly Kayn bypasses it.
                attackable = [e for e in enemy_board if not
                              (self.mechanic(e, "STEALTH") or self.mechanic(e, "IMMUNE"))]
                taunts = [e for e in attackable if self.mechanic(e, "TAUNT")]
                ignore_taunt = any(e.card_id in ("CORE_BT_187", "BT_187") and not e.num("SILENCED")
                                   for e in [entity, *self.board(state, state.local_id)])
                targets = taunts if taunts and not ignore_taunt else attackable
                kills = [e for e in targets if e.health <= self.incoming_damage(e, entity.num("ATK")) and not
                         (self.mechanic(e, "DIVINE_SHIELD") or self.mechanic(e, "IMMUNE"))]
                if kills:
                    value += max(self._kill_value(e, state) for e in kills) * .5
                    reason += "；突袭可立即处理现有敌方随从"
            if self.mechanic(entity, "CHARGE"):
                value += entity.num("ATK") * 2.4
                enemy = self.hero(state, 3 - state.local_id)
                taunts = any(self.mechanic(e, "TAUNT") for e in enemy_board)
                if (enemy and not self.mechanic(enemy, "STEALTH")
                        and self.incoming_damage(enemy, entity.num("ATK")) >= self.effective_health(enemy) > 0
                        and (not taunts or card_id == "CORE_BT_187")):
                    value = 1100
            if card_id == "CORE_BT_187" and any(self.mechanic(e, "TAUNT") for e in enemy_board):
                ready_attack = sum(e.num("ATK") for e in self.board(state, state.local_id) if not e.num("EXHAUSTED"))
                value += ready_attack * 1.8
            if self._lethal_threat(state) and self.mechanic(entity, "TAUNT"):
                value += 12
            return value, "部署冲锋随从，准备即时攻击；" + reason if self.mechanic(entity, "CHARGE") else reason
        if card_id == "END_007":
            # Four effects from one card. An exhausted hero loses only the
            # attack benefit; the damage, one draw and one armor still happen.
            value = 1 + self._draw_value(state, 1) + (1.2 if self._lethal_threat(state) else .45)
            if self._ready_hero(state):
                buff, _ = self._buff_value(entity, state)
                value += max(0, buff)
            return value, "分别计算一次定向伤害、抽一张牌和一点护甲；仅英雄还能攻击时计入一点加攻"
        if self._hero_buff(entity):
            return self._buff_value(entity, state)
        if card_id == "BE_201":
            # One unknown, frozen body: no invented attack/health, immediate
            # trading, taunt or lethal contribution from a random five-drop.
            return (6 if count < 7 else 0), "冻结敌人并召唤未知且被冻结的五费随从，仅保守估计占场价值"
        if card_id == "WW_405":
            return self._lowest_health_damage_value(entity, state)
        if re.search(r"对所有(?:其他)?(?:敌方)?(?:随从|角色)", text) and "伤害" in text and "或者" not in text:
            return self._aoe_value(entity, state)
        if card_id == "CATA_528":
            return (12 if count < 6 else -4), "预埋下回合的3/3嘲讽，保护英雄并发展场面"
        if card_id == "JAIL_732":
            return (13 + min(state.turn, 12) * .4 if count < 7 else -50), "扩展场面并升级后续虚空灵魂"
        if card_id == "EDR_840":
            return 7 + self._draw_value(state, 1) + (3 if count < 7 else -8), "抽牌并提前部署休眠魔种"
        if card_id in ("EDR_820", "EDR_820a"):
            return (16 if count <= 5 else 6 if count == 6 else -30), "提前部署两个休眠魔种"
        if card_id == "DINO_136":
            spaces = min(3, 7 - count)
            if spaces <= 0:
                return -60, "没有空位容纳突袭迅猛龙"
            outcast = hand and entity.id in (hand[0].id, hand[-1].id)
            value = 6 + spaces * 4 + (5 if enemy_board else 0) + (4 if outcast and enemy_board else 0)
            return value, "召唤突袭迅猛龙解场" + ("，利用流放攻击免疫" if outcast else "")
        if card_id == "TLC_902":
            return 6 + self._draw_value(state, 2) + (4 if mana >= self.cost(entity) + 1 else 0), "获取低费毒刺虫，衔接伤害与突袭衍生物"
        if card_id in ("CORE_YOP_001", "YOP_001"):
            return 5 + self._draw_value(state, 1), "发现符合当前场面的流放牌并降低其费用"
        if card_id == "TLC_630t":
            return 7 + (4 if count < 7 else 0), "伤害并召唤突袭衍生物"
        if card_id == "JAIL_891":
            # Generation is conditional on killing its target and is counted there.
            return 1, "使用虚空冲击解场，击杀后补充虚空灵魂"
        if kind == "HERO_POWER":
            if entity.card_id in ("HERO_05bp", "HERO_05bp2"):
                enemy = self.hero(state, 3 - state.local_id)
                amount = self.damage(entity, state)
                if enemy and self.incoming_damage(enemy, amount) >= self.effective_health(enemy) > 0:
                    return 1500, "英雄技能直接斩杀敌方英雄"
                return (amount * self._face_pressure() if enemy and not self.mechanic(enemy, "IMMUNE") else -10), "稳固射击压低敌方英雄生命"
            if "造成" in text:
                return 1, "使用剩余法力发挥英雄技能"
            if "抽" in text:
                hero = self.hero(state, state.local_id)
                safe = hero and self.effective_health(hero) > 10 and not self._lethal_threat(state)
                return (self._draw_value(state, 1, 0) - 3 if safe else -30), "生命安全时补充手牌"
            if "召唤" in text:
                return (4 if count < 7 else -30), "使用剩余法力补充场面"
            return 1, "使用剩余法力发挥英雄技能"
        if "抽" in text or "获取" in text or "发现" in text:
            numbers = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4}
            match = re.search(r"(?:抽|获取)([一两二三四\d])张", text)
            n = numbers.get(match[1], int(match[1]) if match and match[1].isdigit() else 1) if match else 1
            return 2 + self._draw_value(state, n), "补充资源并保留手牌空间"
        if "召唤" in text:
            return (8 + self.cost(entity) if count < 7 else -30), "利用法术补充场面"
        if self.damage(entity, state):
            return 1, "使用定向伤害"
        # Board-playable buffs/removal are evaluated through their legal targets.
        if kind == "SPELL" and ("使" in text or "消灭" in text or "恢复" in text or "变形" in text):
            return 1, "按卡牌文字选择有效目标"
        return -10, "卡牌效果未覆盖，保留资源"

    def _attack_value(self, source, target, state):
        if self._reversed_attack_healing(source, state):
            return -1000, "治疗转伤期间不预支吸血或攻击触发治疗，避免未计入的自伤"
        attack = source.num("ATK")
        if attack <= 0 or target.controller == state.local_id:
            return -100, "无有效攻击"
        if self.tactics is wild_tactics or self._replaces_face_damage(source, target):
            special = wild_tactics.attack_value(self, source, target, state)
            if special is not None:
                return special
        if target.kind == "HERO":
            if self.mechanic(target, "IMMUNE"):
                return -100, "敌方英雄免疫，保留攻击"
            if self.mechanic(target, "DIVINE_SHIELD"):
                return 3 - attack * .35, "用较小攻击破除敌方英雄圣盾"
            if self.incoming_damage(target, attack) >= self.effective_health(target) > 0:
                return 2000, "立即斩杀敌方英雄"
            pressure = self._face_pressure()
            score = 3 + attack * pressure
            if self._lethal_threat(state):
                score -= 15
            reason = "保持进攻压力，攻击敌方英雄"
        else:
            shield = self.mechanic(target, "DIVINE_SHIELD")
            dealt = self.incoming_damage(target, attack)
            kills = not shield and (dealt >= target.health or self.mechanic(source, "POISONOUS"))
            damage_back = 0 if self.mechanic(source, "IMMUNE_WHILE_ATTACKING") else self.incoming_damage(source, target.num("ATK"))
            survives = self.mechanic(source, "DIVINE_SHIELD") or source.health > damage_back
            if source.kind == "HERO":
                lifesteal = self.weapon(state, state.local_id)
                heal = attack if lifesteal and self.mechanic(lifesteal, "LIFESTEAL") else 0
                if self.effective_health(source) + heal <= damage_back:
                    return -1000, "禁止英雄自杀式攻击"
                penalty = damage_back * (1.3 if self.effective_health(source) < 14 else .45)
                if self.effective_health(source) - damage_back < 8:
                    penalty += 8
            else:
                penalty = (0 if survives else self.minion_value(source)) * .8
            score = (self._kill_value(target, state) if kills else 2 + min(dealt, target.health) * .65) - penalty
            if shield:
                score = 3 - attack * .35 - penalty
            if kills and self._lethal_threat(state):
                score += target.num("ATK") * 4 + 4
            if kills and self.mechanic(target, "TAUNT"):
                score += 5
            if source.kind == "HERO" and kills:
                weapon = self.weapon(state, state.local_id)
                if weapon and weapon.card_id == "TIME_020t1":
                    score += self._draw_value(state, 1, 0) + 2
            reason = "处理传送门恶魔，推进布洛克斯加" if target.card_id in PORTAL_DEMONS else (
                "优先击杀威胁随从，争取优势交换" if kills else "先破圣盾或削血，衔接后续攻击")
        if source.kind == "HERO":
            weapon = self.weapon(state, state.local_id)
            if weapon and weapon.card_id == "JAIL_730":
                score += self._draw_value(state, 1, 0)
            discard, victims = self._time_claw_discard_cost(weapon, state)
            if victims:
                score -= discard
                names = "、".join(e.name or e.card_id for e in victims)
                reason += f"；时空之爪本次攻击后弃最高费手牌（{names}），计入资源损失{discard:.1f}"
            # Do not swing before an affordable useful hero buff has been considered.
            buffs = [state.entity(o.entity_id) for o in state.options if o.legal and o.entity_id
                     and state.entity(o.entity_id).id != source.id and self._hero_buff(state.entity(o.entity_id))]
            if buffs and score < 1000:
                score -= max(0, max(self._buff_value(e, state)[0] for e in buffs)) * .7
        else:
            # A small rush token should attack before our all-minion ping removes it.
            aoe = [e for e in state.group(state.local_id, "HAND") if e.card_id == "CATA_526" and self.cost(e) <= self.mana(state)]
            if aoe and source.health <= self.incoming_damage(source, self.damage(aoe[0], state)):
                score += 7
        return score, reason

    def _mana_fill(self, state, source):
        left = self.mana(state) - self.cost(source)
        if left <= 0:
            return .8
        costs = [self.cost(e) for e in state.group(state.local_id, "HAND") if e.id != source.id and 0 < self.cost(e) <= left]
        reachable = {0}
        for cost in costs:
            reachable |= {x + cost for x in list(reachable) if x + cost <= left}
        return max(reachable) * .22

    def _attack_damage_followup(self, state, action):
        """One visible attack, then an already legal, affordable damage spell.

        This deliberately covers plain directed damage and the observed Heat
        Wave single-enemy position, not arbitrary card text or random chains.
        No state is changed and the real next option packet is still re-planned.
        """
        source, target = state.entity(action.source), state.entity(action.target)
        if self._reversed_attack_healing(source, state):
            return None
        if (source.controller != state.local_id or source.zone != "PLAY"
                or source.kind not in ("MINION", "HERO") or source.num("ATK") <= 0
                or target.controller != 3 - state.local_id or target.zone != "PLAY"
                or target.kind != "MINION" or self.dormant(target)
                or self.mechanic(target, "IMMUNE")
                or self.mechanic(target, "DEATHRATTLE") or self.mechanic(target, "REBORN")):
            return None
        if not any(o.legal and o.entity_id == source.id and target.id in o.targets for o in state.options):
            return None
        # Do not predict rerouted attacks, weapon triggers, or unknown damage /
        # attack-triggered effects. END_022's damaged spellpower is explicit and
        # does not change this physical attack or our following damage spell.
        if source.kind == "HERO" and self.weapon(state, state.local_id):
            return None
        for entity in self.board(state, 1) + self.board(state, 2):
            text = self.text(entity)
            if self.mechanic(entity, "FORGETFUL") or re.search(r"随机|几率|攻击时|攻击后|在[^。]*攻击|每当[^。]*(?:攻击|伤害)", text):
                return None
            if entity.card_id != "END_022" and re.search(r"受(?:到)?[^。]*伤害[^。]*(?:时|后)|受伤时", text):
                return None
        retaliation = 0 if self.mechanic(source, "IMMUNE_WHILE_ATTACKING") else self.incoming_damage(source, target.num("ATK"))
        if self.effective_health(source) <= retaliation:
            return None
        if source.kind == "MINION" and retaliation > 0 and self.mechanic(target, "POISONOUS"):
            return None
        shield = self.mechanic(target, "DIVINE_SHIELD")
        dealt = self.incoming_damage(target, source.num("ATK"))
        if (not shield and self.mechanic(source, "POISONOUS")) or dealt >= target.health:
            return None  # The attack already kills; there is no two-step benefit.
        remaining = target.health - dealt
        best = None
        for option in state.options:
            spell = state.entity(option.entity_id)
            if (not option.legal or option.subs or target.id not in option.targets
                    or spell.zone != "HAND" or spell.controller != state.local_id or spell.kind != "SPELL"
                    or self.cost(spell) > self.mana(state)):
                continue
            text = self.text(spell)
            plain_damage = re.fullmatch(r"(?:对一个(?:敌方)?(?:随从|角色)\s*)?造成\s*\d+\s*点伤害[。！!]?", text)
            heat_wave = spell.card_id == "WW_377" and len(self.board(state, 3-state.local_id)) == 1
            if not (plain_damage or heat_wave):
                continue
            amount = self.damage(spell, state) * self.damage_multiplier(target)
            if amount < remaining:
                continue
            # Replace the first attack's partial-damage credit with the removed
            # threat's value, retaining its retaliation penalty. The +3 is the
            # same bounded sequence preference used by the attack-only search.
            partial = 3 - source.num("ATK") * .35 if shield else 2 + min(dealt, target.health) * .65
            base, _ = self._attack_value(source, target, state)
            score = base - partial + self._kill_value(target, state) + 3
            if best is None or score > best[0]:
                best = (score, f"先攻击削血或破盾，再以手中{spell.name or spell.card_id}补刀（费用与合法目标已核对，攻击后重算）")
        return best

    def _outcast_setup(self, state, source):
        """Clear one cheap edge card before the adjacent Outcast, within this turn's budget."""
        hand = state.group(state.local_id, "HAND")
        if source.zone != "HAND" or len(hand) < 3:
            return 0, ""
        next_card = None
        if hand[0].id == source.id:
            next_card = hand[1]
        elif hand[-1].id == source.id:
            next_card = hand[-2]
        if not next_card or not self.mechanic(next_card, "OUTCAST"):
            return 0, ""
        available = self.mana(state) + (1 if "COIN" in source.card_id or source.name == "幸运币" else 0)
        if self.cost(source) + self.cost(next_card) > available:
            return 0, ""
        # Only promote an independently useful edge action; do not waste an unknown spell.
        value, _ = self._play_value(source, state)
        if value <= 0:
            return 0, ""
        if next_card.card_id == "DINO_136" and self.board(state, 3 - state.local_id):
            followup_value, _ = self._play_value(next_card, state)
            bonus = max(14, followup_value - value + 3)
        else:
            bonus = 7
        return bonus, f"先移走边缘牌，为 {next_card.name or next_card.card_id} 激活流放"

    def _defensive_damage_plan(self, state, candidates):
        """At most two verified damage spells to remove visible lethal pressure.

        Only the first action gets priority. Its real receipt/options must arrive
        before choosing again; this is not a queue of predicted game inputs.
        """
        own = self.hero(state, state.local_id)
        enemies = self.board(state, 3 - state.local_id)
        friends = self.board(state, state.local_id)
        if not own or self.effective_health(own) <= 0 or not enemies:
            return None
        # This small model does not forecast taunt trades or secret reactions.
        if any(self.mechanic(e, "TAUNT") for e in friends) or state.group(3 - state.local_id, "SECRET"):
            return None
        for entity in friends + enemies:
            if entity.num("ASSEMBLED_MINION") and self._assembled_parts(entity) is None:
                return None
            text = self.text(entity)
            # This verified end-of-turn hand generation cannot react during
            # the spell sequence. Do not credit its later card or widen this
            # exception to unknown start/end-turn damage or board effects.
            delayed_hand_card = (entity.controller == state.local_id and entity.card_id == "WW_827"
                                 and text == "在你的回合结束时，获取一张1/2并具有嘲讽的雏龙。")
            if ((self.mechanic(entity, "TRIGGER_VISUAL") and not delayed_hand_card)
                    or self.mechanic(entity, "SPELLBURST")
                    or (entity.controller != state.local_id and self.mechanic(entity, "AURA"))
                    or (not entity.num("SILENCED") and re.search(
                        r"每当|受到[^。]*伤害[^。]*(?:时|后)|受伤时|(?:施放|使用)[^。]*法术[^。]*(?:时|后)", text))):
                return None
        enemy_hero = self.hero(state, 3 - state.local_id)
        enemy_weapon = self.weapon(state, 3 - state.local_id)
        hero_attack = max(enemy_hero.num("ATK") if enemy_hero else 0,
                          enemy_weapon.num("ATK") if enemy_weapon else 0)
        if enemy_hero and self.mechanic(enemy_hero, "WINDFURY"):
            hero_attack *= 2

        def attack(entity):
            # Temporary sleep/exhaustion can expire at the opponent's turn.
            # Only an explicit permanent card restriction removes its pressure.
            if self._replaces_face_damage(entity, own) or not entity.num("SILENCED") and "无法攻击" in self.text(entity):
                return 0
            return entity.num("ATK") * (2 if self.mechanic(entity, "WINDFURY") else 1)

        incoming = hero_attack + sum(attack(e) for e in enemies)
        if incoming < self.effective_health(own):
            return None
        by_id = {e.id: e for e in enemies}
        spells = []
        for action in candidates:
            source = state.entity(action.source)
            if (action.kind != "play" or action.sub_index != -1 or source.kind != "SPELL"
                    or source.zone != "HAND" or source.controller != state.local_id
                    or (self._healing_reversed(state) and self.mechanic(source, "LIFESTEAL"))):
                continue
            option = next((o for o in state.options if o.index == action.option_index
                           and o.entity_id == source.id and o.legal and not o.subs), None)
            if option is None or self.cost(source) > self.mana(state):
                continue
            text = self.text(source)
            direct = re.fullmatch(r"(?:对一个(?:敌方)?(?:随从|角色)\s*)?造成\s*(\d+)\s*点伤害[。！!]?", text)
            # A shuffle into our deck is not a draw, damage trigger, or extra
            # board effect. Conditional/random/repeating clauses are excluded.
            aoe = re.fullmatch(r"对所有敌方随从造成\s*(\d+)\s*点伤害[。！!]?"
                               r"(?:将[^。！!]+洗入你的牌库[。！!]?)?", text)
            bottled = self._bottled_shadow_damage(source, state)
            if source.card_id == "WW_393t" and not bottled:
                continue
            if bottled and action.target in by_id and action.target in option.targets:
                targets, amount = (action.target,), bottled
            elif direct and action.target in by_id and action.target in option.targets:
                targets, amount = (action.target,), int(direct[1])
            elif aoe and not action.target and not option.has_targets:
                targets, amount = tuple(by_id), int(aoe[1])
            else:
                continue
            if not bottled:
                amount += self.spell_power(state)
            if amount > 0:
                spells.append((action, targets, amount, self.cost(source)))

        def apply(health, shields, spell):
            action, targets, amount, _ = spell
            health, shields = dict(health), set(shields)
            if action.target and health[action.target] <= 0:
                return None
            for eid in targets:
                entity = by_id[eid]
                if health[eid] <= 0 or self.mechanic(entity, "IMMUNE"):
                    continue
                if eid in shields:
                    shields.remove(eid)
                    continue
                health[eid] -= amount * self.damage_multiplier(entity)
                if health[eid] <= 0:
                    # The observed armor-only deathrattle changes no attack pool.
                    armor_only = re.fullmatch(r"(?:嘲讽。)?(?:战吼[，,、])?亡语[：:]获得\d+点护甲值。?",
                                              self.text(entity))
                    if (self.mechanic(entity, "REBORN")
                            or (self.mechanic(entity, "DEATHRATTLE") and not armor_only)):
                        return None
            return health, shields

        initial_health = {eid: e.health for eid, e in by_id.items()}
        initial_shields = {eid for eid, e in by_id.items() if self.mechanic(e, "DIVINE_SHIELD")}
        best = None
        for first in spells:
            after_first = apply(initial_health, initial_shields, first)
            if after_first is None:
                continue
            sequences = [([first], after_first)]
            for second in spells:
                if (second[0].source == first[0].source or first[3] + second[3] > self.mana(state)):
                    continue
                after_second = apply(*after_first, second)
                if after_second is not None:
                    sequences.append(([first, second], after_second))
            for sequence, (health, _) in sequences:
                remaining = hero_attack + sum(attack(by_id[eid]) for eid, hp in health.items() if hp > 0)
                if remaining >= self.effective_health(own):
                    continue
                key = (len(sequence), sum(item[3] for item in sequence), remaining)
                if best is None or key < best[0]:
                    best = (key, sequence, remaining)
        if best is None:
            return None
        _, sequence, remaining = best
        names = [state.entity(item[0].source).name or state.entity(item[0].source).card_id for item in sequence]
        reason = ("优先使用" + "→".join(names) + "消除可见场面致死压力；已核对费用和合法目标，每步执行后重算")
        return sequence[0][0], 600 + min(100, incoming - remaining), reason

    def _defensive_rush_plan(self, state, candidates):
        """One verified Rush deployment plus at most four visible minion attacks.

        Only the next real action is promoted. Beneficial known summons and
        WW_420's shield/lifesteal are omitted, never credited as certain outcomes.
        """
        me = state.local_id
        own = self.hero(state, me)
        friends, enemies = self.board(state, me), self.board(state, 3 - me)
        if self._healing_reversed(state):
            return None  # This deployment/attack model does not simulate one-shot healing conversion.
        if (not own or self.effective_health(own) <= 0 or not enemies
                or any(self.mechanic(e, "TAUNT") for e in friends)
                or state.group(me, "SECRET") or state.group(3 - me, "SECRET")):
            return None
        # Summoning or attacking minions can trigger either player's weapon.
        # Only known inert/stat-keyword weapons fit this combat-only model;
        # lack of a trigger tag does not establish that rules text is harmless.
        for owner in (me, 3 - me):
            for equipped in state.group(owner, "PLAY", "WEAPON"):
                if not self.card(equipped) or any(self.mechanic(equipped, key) for key in
                        ("TRIGGER_VISUAL", "AURA", "SPELLBURST", "DEATHRATTLE", "MEGA_WINDFURY")):
                    return None
                weapon_text = "" if equipped.num("SILENCED") else self.text(equipped)
                if re.sub(r"(?:风怒|吸血|剧毒)[。 ，,；;]*", "", weapon_text).strip():
                    return None
        enemy_hero, weapon = self.hero(state, 3 - me), self.weapon(state, 3 - me)
        hero_attack = max(enemy_hero.num("ATK") if enemy_hero else 0, weapon.num("ATK") if weapon else 0)
        if ((enemy_hero and self.mechanic(enemy_hero, "WINDFURY"))
                or (weapon and self.mechanic(weapon, "WINDFURY"))):
            hero_attack *= 2
        if hero_attack + sum(e.num("ATK") * (2 if self.mechanic(e, "WINDFURY") else 1)
                             for e in enemies if not self._replaces_face_damage(e, own)) < self.effective_health(own):
            return None

        known_text = {
            "YOG_506": "突袭。亡语：召唤一只属性值等同于本随从攻击力的奇美拉。",
            "WW_420": "突袭。每当本随从攻击时，获得圣盾。（50%的几率改为获得吸血。）",
            "BE_209": "战吼：在本局对战的剩余时间内，你召唤的元素的属性值变为5/5。",
        }

        def supported(entity, deploying=False):
            if not self.card(entity):
                return False
            if entity.num("ASSEMBLED_MINION") and self._assembled_parts(entity) is None:
                return False
            text = "" if entity.num("SILENCED") else self.text(entity)
            known = not entity.num("SILENCED") and known_text.get(entity.card_id) == text
            if deploying and (self.mechanic(entity, "BATTLECRY") or "战吼" in text):
                return False
            if (self.mechanic(entity, "AURA") or self.mechanic(entity, "SPELLBURST")
                    or self.mechanic(entity, "MEGA_WINDFURY")):
                return False
            if entity.controller != me and (self.mechanic(entity, "DEATHRATTLE")
                                             or self.mechanic(entity, "REBORN")):
                return False
            if self.mechanic(entity, "DEATHRATTLE") and not (known and entity.card_id == "YOG_506"):
                return False
            if self.mechanic(entity, "FORGETFUL") and not (known and entity.card_id == "WW_420"):
                return False
            if self.mechanic(entity, "TRIGGER_VISUAL") and not known:
                return False
            if known:
                # BE_209 only alters future friendly elemental summons. This
                # search creates no opposing bodies, including deathrattles.
                return entity.controller == me or entity.card_id == "BE_209"
            remainder = re.sub(r"(?:突袭|冲锋|嘲讽|圣盾|吸血|风怒|剧毒|潜行|复生|"
                               r"法术伤害\+\d+|过载[：:]?（\d+）)[。 ，,；;]*", "", text)
            return not remainder.strip()

        if not all(supported(e) for e in friends + enemies):
            return None
        attacks = [o for o in state.options if o.legal and not o.subs and o.targets
                   and state.entity(o.entity_id).kind == "MINION"
                   and state.entity(o.entity_id).zone == "PLAY"
                   and state.entity(o.entity_id).controller == me]

        def project(source=None):
            simulated = copy(state)
            simulated.entities = {eid: Entity(e.id, e.card_id, e.name, dict(e.tags))
                                  for eid, e in state.entities.items()}
            for entity in friends:
                simulated.entity(entity.id).tags["DEATHRATTLE"] = "0"
            options = list(attacks)
            if source is not None:
                body = simulated.entity(source.id)
                body.tags.update(ZONE="PLAY", EXHAUSTED="0", JUST_PLAYED="1",
                                 NUM_TURNS_IN_PLAY="0", NUM_ATTACKS_THIS_TURN="0", DEATHRATTLE="0")
                targets = [e.id for e in enemies if not self.mechanic(e, "IMMUNE")
                           and not self.mechanic(e, "STEALTH")]
                taunts = {e.id for e in enemies if self.mechanic(e, "TAUNT")}
                if taunts:
                    targets = [eid for eid in targets if eid in taunts]
                options.append(Option(-1, "POWER", source.id, targets=targets, has_targets=True))
            return self._attack_plan(simulated, options, defense_only=True)

        plan = project()
        if plan:
            first = next((a for a in candidates if a.kind == "attack" and
                          (a.source, a.target) == plan[0]), None)
            if first:
                return first, 650, "优先按当前合法攻击解除可见致死压力；不计未知触发，每次攻击后重算"
        if len(friends) >= 7:
            return None
        deployments = []
        for action in candidates:
            source = state.entity(action.source)
            if (action.kind != "play" or action.target or action.sub_index != -1
                    or source.kind != "MINION" or source.zone != "HAND"
                    or source.controller != me or self.cost(source) > self.mana(state)
                    or not self.mechanic(source, "RUSH") or source.num("ATK") <= 0
                    or source.health <= 0 or self.dormant(source) or source.num("CANT_ATTACK")
                    or source.num("FROZEN")
                    or not supported(source, deploying=True)):
                continue
            option = next((o for o in state.options if o.index == action.option_index
                           and o.entity_id == source.id and o.legal and not o.subs
                           and not o.has_targets), None)
            if option is not None and project(source):
                deployments.append(action)
        if not deployments:
            return None
        first = min(deployments, key=lambda a: (self.cost(state.entity(a.source)), -a.score))
        return first, 640, "先部署已知突袭随从，配合现有攻击解除可见致死压力；部署后读取实际合法目标重算"

    def _yogg_ability_value(self, ability, target, state):
        """Value only the known ability; the two ensuing random spells are unknown."""
        random_note = "；随后两个随机法术不计确定收益或斩杀"
        if ability.card_id == "YOG_516t":
            if (target is None or target.controller != 3-state.local_id
                    or target.kind != "MINION" or target.zone != "PLAY" or self.dormant(target)
                    or len(state.group(state.local_id, "PLAY", "MINION")) >= 7):
                return -100, "夺取控制权需要合法敌方随从及己方空位"
            # Control change does not trigger deathrattles or portal kill rewards.
            value = self.minion_value(target) * 1.65
            if self._lethal_threat(state):
                value += target.num("ATK") * 1.7 + (8 if self.mechanic(target, "TAUNT") else 0)
            return min(200, value), "夺取敌方威胁并增加己方场面，不预支其本回合攻击" + random_note
        if ability.card_id == "YOG_516t2":
            enemies = self.board(state, 3-state.local_id)
            if target is not None or len(enemies) < 2:
                return -10, "敌方不足两个随从，互相攻击没有已知收益" + random_note
            value = 0.0
            for victim in enemies:
                if (self.mechanic(victim, "IMMUNE") or self.mechanic(victim, "DIVINE_SHIELD")
                        or self.mechanic(victim, "DEATHRATTLE") or self.mechanic(victim, "REBORN")):
                    continue
                fractions = []
                for attacker in enemies:
                    if attacker.id == victim.id:
                        continue
                    damage = self.incoming_damage(victim, attacker.num("ATK"))
                    if damage > 0 and self.mechanic(attacker, "POISONOUS"):
                        damage = victim.health
                    fractions.append(min(1, damage / max(1, victim.health)))
                # A discounted pressure estimate, not an ordered combat simulation:
                # earlier deaths can prevent later attacks and targets are random.
                fraction = sum(fractions) / max(1, len(fractions))
                value += self.minion_value(victim) * fraction * .55
            return min(150, value), "按敌方现有身材估计随机互攻潜力，不保证清场或移除指定随从" + random_note
        if ability.card_id == "YOG_516t3":
            if target is not None:
                return -100, "触须攒聚不需要目标"
            room = max(0, 10 - len(state.group(state.local_id, "HAND")))
            if not room:
                return -10, "手牌已满，填充触须没有确定收益" + random_note
            value = min(12, room * 1.8)
            # This generates cards, so do not charge fatigue as if drawing. A
            # full hand with no mana to spend a tentacle risks burning next draw.
            if self.mana(state) < 1:
                value -= 7
            return value, f"按{room}个手牌空位补充1/1触须，并考虑满手烧牌；不预测触须随机法术" + random_note
        return -100, "未知泰坦能力，保留而不猜测"

    def _titan_candidates(self, state, source, option):
        god_powers = old_gods.ABILITIES.get(source.card_id, ()) if self.tactics else ()
        if option.error != "NONE" or not (source.card_id == "YOG_516" or god_powers) or source.num("SILENCED"):
            return []
        supported = god_powers or YOGG_ABILITIES
        candidates = []
        for sub in option.subs:
            ability = state.entity(sub.entity_id)
            if not sub.legal or ability.card_id not in supported:
                continue
            # A stolen-target ability with a missing target packet must not be
            # emitted as an untargeted click. Other abilities are untargeted.
            if (ability.card_id == "YOG_516t" or ability.card_id in old_gods.TARGETED) != bool(sub.targets):
                continue
            for target_id in sub.targets or [0]:
                if source.card_id == "BE_017" and target_id == source.id:
                    continue
                target = state.entity(target_id) if target_id else None
                if source.card_id == "BE_017":
                    value, reason = wild_tactics.nzoth_ability_value(self, ability, target, state)
                elif god_powers:
                    value, reason = old_gods.ability_value(self, source, ability, target, state)
                else:
                    value, reason = self._yogg_ability_value(ability, target, state)
                if value > 0:
                    candidates.append(Action("titan", source.id, target_id, score=value,
                                             reason=f"使用{ability.name or ability.card_id}：{reason}", sub_index=sub.index,
                                             option_index=option.index))
        return candidates

    def _location_candidates(self, state, source, option):
        if source.card_id == "JAIL_511" and self.tactics is standard_tactics:
            if option.kind != "POWER" or not option.legal or option.subs or option.has_targets or source.num("EXHAUSTED"):
                return []
            special = standard_tactics.location_value(self, source, state)
            if special is None:
                return []
            score, reason = special
            return [Action("location", source.id, score=score, reason=reason, option_index=option.index)]
        targeted = LOCATION_TARGETED.get(source.card_id)
        if (targeted is None or option.kind != "POWER" or not option.legal or option.subs
                or option.has_targets != targeted):
            return []
        if targeted:
            actions = []
            for eid in option.targets:
                target = state.entity(eid)
                if target.kind != "MINION" or target.zone != "PLAY" or self.dormant(target):
                    continue
                hit = self.incoming_damage(target, 1)
                if target.controller == state.local_id:
                    ready = any(o.entity_id == eid and o.legal and o.targets and not o.subs for o in state.options)
                    if hit >= target.health or not ready or self.mechanic(target, "DIVINE_SHIELD"):
                        continue
                    value, why = 6, "用赤红深渊强化可立即攻击且能承受伤害的随从"
                elif hit >= target.health:
                    value, why = self._kill_value(target, state) + 2, "用赤红深渊移除敌方残血随从"
                else:
                    continue
                actions.append(Action("location", source.id, eid, score=value, reason=why, option_index=option.index))
            return actions
        if source.card_id == "BE_251":
            value = self._draw_value(state, 1, freed=0)
            why = "用星界之泉抽牌，按当前手牌空间估值"
        else:
            occupied = sum(e.kind in ("LOCATION", "MINION") for e in state.group(state.local_id, "PLAY"))
            if occupied >= 7:
                return []
            if source.card_id == "BE_561":
                hero = self.hero(state, state.local_id)
                empowered = hero and hero.num("ARMOR") >= 3
                value = 18 if empowered else 10
                why = "起源熔炉消耗三点护甲召唤6/6嘲讽" if empowered else "起源熔炉召唤3/3嘲讽"
            else:
                value, why = 8, "下水道管网召唤带抽牌亡语的2/1随从"
        return [Action("location", source.id, score=value, reason=why, option_index=option.index)]

    def choose(self, state: GameState) -> Action | None:
        self.cards.enrich(state)
        self.opponent_guide = self._read_opponent(state)
        choice = state.local_choice()
        if choice and choice.kind != "MULLIGAN":
            return self._choose_discover(state, choice)
        if not state.local_id or not state.my_turn or not state.options_valid or state.complete:
            return None
        candidates = []
        attack_options = []
        by_source = {}
        for item in state.options:
            if item.entity_id:
                by_source.setdefault(item.entity_id, []).append(item)
        for option in state.options:
            if option.kind == "END_TURN" or not option.entity_id:
                continue
            source = state.entity(option.entity_id)
            if source.controller != state.local_id:
                continue
            if source.zone == "PLAY" and source.kind == "LOCATION":
                candidates.extend(self._location_candidates(state, source, option))
                continue
            if source.zone == "HAND" and not option.subs:
                siblings = by_source.get(source.id, [])
                if any(item.subs for item in siblings):
                    # Forge/Trade can share the same entity with normal play.
                    # The normal Choose One branch retains its actual suboption;
                    # a second targetless POWER must not be played as that card.
                    continue
                if len(siblings) > 1 and (self.mechanic(source, "FORGE") or self.mechanic(source, "TRADEABLE")
                                          or source.num("DECK_ACTION_COST") > 0):
                    # Without distinguishable suboptions the present parser has
                    # no reliable main-branch discriminator. Do not guess.
                    continue
            if source.zone == "PLAY" and source.kind in ("MINION", "HERO"):
                if option.subs:
                    # Activated Titan abilities are not minion attacks, even
                    # when their legal targets happen to be enemy minions.
                    if source.kind == "MINION":
                        candidates.extend(self._titan_candidates(state, source, option))
                    continue
                if not option.legal:
                    continue
                if self._reversed_attack_healing(source, state):
                    continue
                attack_options.append(option)
                for target_id in option.targets:
                    target = state.entity(target_id)
                    score, reason = self._attack_value(source, target, state)
                    candidates.append(Action("attack", source.id, target_id, score=score, reason=reason,
                                             option_index=option.index))
                continue
            if source.zone not in ("HAND", "PLAY") or (source.zone == "PLAY" and source.kind != "HERO_POWER"):
                continue
            if (self._healing_reversed(state) and source.kind == "SPELL"
                    and self.mechanic(source, "LIFESTEAL")):
                continue  # No unsupported Lifesteal spell can gain a defensive-plan override.
            branches = [(None, option)] if not option.subs else [(sub.index, sub) for sub in option.subs]
            if option.error != "NONE":
                continue
            for sub_index, branch in branches:
                if not branch.legal:
                    continue
                effect = state.entity(branch.entity_id) if sub_index is not None else source
                if self._healing_reversed(state) and "恢复" in self.text(effect) and not branch.targets:
                    continue  # Untargeted/triggered healing chains have no verified conversion model.
                if source.card_id == "TTN_754" and self.board(state, state.local_id) and not branch.targets:
                    continue
                if (self._returns_hand_to_deck(effect) and not branch.targets
                        and any(e.id != source.id for e in state.group(state.local_id, "HAND"))):
                    # A partial/stale option packet must not turn a required hand
                    # target into an untargeted play. An empty hand may legally
                    # fizzle the battlecry if the client explicitly allows it.
                    continue
                if source.card_id == "DEEP_027" and sub_index is not None:
                    score, reason = self._dark_guardian_cost(effect, source, state)
                else:
                    score, reason = self._play_value(effect, state)
                if source.kind == "MINION" and sub_index is not None:
                    score += self.minion_value(source) * .6
                score += self._mana_fill(state, source)
                setup_bonus, setup_reason = self._outcast_setup(state, source)
                score += setup_bonus
                if setup_reason:
                    reason += "；" + setup_reason
                targets = branch.targets or [0]
                for target_id in targets:
                    value, why = self._target_value(effect, state.entity(target_id), state) if target_id else (0, "")
                    candidates.append(Action("hero_power" if source.kind == "HERO_POWER" else "play", source.id, target_id,
                                             score=score + value, reason=reason + ("；" + why if why else ""),
                                             sub_index=sub_index if sub_index is not None else -1,
                                             option_index=option.index))
        if any(a.kind == "attack" and a.score > 0 for a in candidates):
            for action in candidates:
                if action.kind == "play" and state.entity(action.source).card_id == "BE_009":
                    action.score, action.reason = -12, "尤格会结束当前回合，先完成有收益的攻击"
        plan = self._attack_plan(state, attack_options)
        if plan:
            first, lethal = plan
            for action in candidates:
                if action.kind == "attack" and (action.source, action.target) == first:
                    action.score += 3000 if lethal else (8 if self._lethal_threat(state) else 3)
                    if lethal:
                        action.reason = "按可见场面规划攻击顺序以达成斩杀（每次操作后重新校验）"
        for action in candidates:
            if action.kind == "attack" and action.score < 1000:
                followup = self._attack_damage_followup(state, action)
                if followup and followup[0] > action.score:
                    action.score, action.reason = followup
        defense = self._defensive_damage_plan(state, candidates)
        if defense:
            first, score, reason = defense
            if first.score < score:
                first.score, first.reason = score, reason
        rush_defense = self._defensive_rush_plan(state, candidates)
        if rush_defense:
            first, score, reason = rush_defense
            if first.score < score:
                first.score, first.reason = score, reason
        finish = self._face_damage_plan(state, candidates)
        if finish:
            first, first.reason = finish
            first.score = 1800
        self._play_before_claw_swing(state, candidates)
        if self.tactics is standard_tactics:
            standard_tactics.sequence(self, state, candidates)
        if self.tactics and self.family in ("pure-paladin", "holy-paladin", "cta-paladin"):
            paladin.sequence_ladder(self, state, candidates)
        if self.paladin_deck:
            paladin.sequence_maul(self, state, candidates)
            paladin.sequence_flight(self, state, candidates)
        self.last_candidates = sorted(candidates, key=lambda a: a.score, reverse=True)
        if self.last_candidates and self.last_candidates[0].score > 0:
            return self.last_candidates[0]
        end = next((o for o in state.options if o.kind == "END_TURN"), None)
        if end:
            return Action("end_turn", reason="可执行的有收益行动已完成，结束回合", option_index=end.index)
        return None

    def _choose_discover(self, state, choice):
        if not choice.entities:
            return None
        source = state.entities.get(getattr(choice, "source", 0))
        assembly_markers = any(state.entity(eid).num(key) == 1 for eid in choice.entities
                               for key in ("CRAFTABLE_FIRST_HALF_DBID", "CRAFTABLE_SECOND_HALF_DBID"))
        if assembly_markers or (source and source.num("ASSEMBLE_TARGET")):
            return self._choose_assemble(state, choice)
        ranked = []
        discover = source and (self.mechanic(source, "DISCOVER") or "发现" in self.text(source))
        for index, eid in enumerate(choice.entities):
            entity = state.entity(eid)
            value, why = self._play_value(entity, state)
            # Discover is about future usefulness, not just affordability this instant.
            value += max(0, 7 - self.cost(entity)) * .6
            text = self.text(entity)
            if "对所有" in text and "伤害" in text:
                value = self._aoe_value(entity, state)[0]
            if entity.kind == "MINION":
                value = self.minion_value(entity) - self.cost(entity) * 1.2
                if self.mechanic(entity, "TAUNT") and self._lethal_threat(state):
                    value += 10
            if len(state.group(state.local_id, "HAND")) <= 4 and ("抽" in text or "发现" in text):
                value += 4
            if discover and self.style and self.card(entity).get("collectible"):
                features = DraftAdvisor.features(self.card(entity))
                playable = self.cost(entity) <= self.mana(state)
                if self._lethal_threat(state) and playable and (features.removal or self.mechanic(entity, "TAUNT")):
                    value += 6
                    why += "，本回合能帮助防守"
                elif self.style in ("tempo", "burn") and playable and (features.body or self._direct_burn(entity, state)):
                    value += 3
                    why += "，可在本回合接续进攻"
                elif self.style in ("value", "control") and features.resources and len(state.group(state.local_id, "HAND")) < 7:
                    value += 3
                    why += "，能补充后续资源"
            ranked.append((value, index, eid, why))
        score, index, eid, why = max(ranked)
        return Action("choice", source=eid, choice_index=index, score=score,
                      reason=f"选择 {state.entity(eid).name or state.entity(eid).card_id}：{why}")

    def _choose_assemble(self, state, choice):
        source = state.entities.get(getattr(choice, "source", 0))
        if (not source or source.controller != state.local_id or source.kind != "MINION"
                or source.zone != "PLAY" or choice.done or choice.kind != "GENERAL"
                or choice.minimum != 1 or choice.maximum != 1 or len(set(choice.entities)) != 4):
            return None
        output = state.entities.get(source.num("ASSEMBLE_TARGET"))
        if (not output or output.controller != state.local_id or output.kind != "MINION"
                or output.zone not in ("SETASIDE", "HAND") or output.num("CREATOR") != source.id
                or output.num("ATK") < 0 or output.health <= 0):
            return None
        base = self._assembled_parts(output)
        if base is None:
            return None
        offers = []
        groups = {}
        for index, eid in enumerate(choice.entities):
            donor = state.entity(eid)
            upper = donor.tags.get("CRAFTABLE_SECOND_HALF_DBID") == "1"
            lower = donor.tags.get("CRAFTABLE_FIRST_HALF_DBID") == "1"
            if (donor.controller != state.local_id or donor.kind != "MINION" or donor.zone != "SETASIDE"
                    or donor.num("CREATOR") != source.id or donor.num("CRAFTABLE_OUTPUT_POWER") != 1
                    or upper == lower):
                return None
            half = 0 if upper else 1
            groups.setdefault(donor.card_id, []).append(half)
            parts = self._assembly_parts(donor.card_id)
            if parts is not None:
                result = list(base)
                result[half] = parts[half]
                if (result[0] in {"流放：", "战吼：", "亡语：", "突袭。亡语：", "战吼：如果你控制着其他机械，"}
                        and result[1] in {"抽一张牌。", "发现一张机械牌。", "对所有敌方随从造成1点伤害。"}):
                    offers.append((index, eid, half, tuple(result)))
        if len(groups) != 2 or any(sorted(halves) != [0, 1] for halves in groups.values()):
            return None
        if not offers:
            return None
        ranked = []
        for index, eid, half, (trigger, payload) in offers:
            # All choices keep the center body's cost/stats. Only the selected
            # trigger OR payload changes; never score the donor's 3/4 body.
            value = 5 + (1.5 + 1.45 * output.num("ATK") + .75 * output.health) * .75
            if trigger == "战吼：":
                likelihood = 1.0
            elif "亡语" in trigger:
                likelihood = .65
            elif trigger == "流放：":
                likelihood = .45
            else:
                likelihood = .35  # Future mechanical board condition is not guaranteed.
            if payload == "抽一张牌。":
                value += 4 * likelihood
            elif payload == "发现一张机械牌。":
                value += 4.5 * likelihood
            else:
                # No imaginary future enemy board or guaranteed delayed clear.
                value += likelihood * sum(min(1, e.health) * .6 for e in self.board(state, 3-state.local_id))
            if "突袭" in trigger:
                value += 1.5  # Known ability to exchange, not an invented current target.
            reason = (f"拼装替换{'触发' if half == 0 else '效果'}部分，保留{self.cost(output)}费"
                      f"{output.num('ATK')}/{output.health}；{trigger}{payload}；条件或延迟收益已折算")
            ranked.append(Action("choice", source=eid, choice_index=index, score=value, reason=reason))
        return max(ranked, key=lambda action: action.score)

    def mulligan(self, state: GameState, choice: Choice) -> list[int]:
        self.cards.enrich(state)
        hand = [e for e in state.mulligan_slots(choice) if e.card_id]
        if self.strategy == "arena" or any(mode in state.game_type.upper() for mode in ("ARENA", "DRAFT", "UNDERGROUND")):
            return self._arena_mulligan(state, hand)
        if self.family in ("pure-paladin", "cta-paladin") or self.tactics and self.family == "holy-paladin":
            return paladin.mulligan(self, state, hand)
        excluded = self.tactics.weak_openers(self, state, hand) if self.tactics else set()
        offered = [e for e in hand if e.id not in excluded]
        key = self.cards.printing_key
        keep = set()
        if self.core_plan:
            keep.update(e.id for e in offered if self.is_deck_core(e.card_id) and self._quest_opener(e))
        openers = self.guide.openers.split() if self.guide else ()
        # Skip generic early-body keeps for cards whose text rewards staying in
        # the deck, or being summoned from hand alongside a particular opener.
        opening_plan = study_for(self.guide, state.format_type) if self.tactics else None
        paired = dict(opening_plan.pairs) if opening_plan else {}
        enablers = {**(PAIRED_KEEPS.get(self.guide.key, {}) if self.guide else {}), **paired}
        situational = {key(cid) for cid in enablers}
        if opening_plan:
            situational.update(key(cid) for cid in opening_plan.toss.split())
        for cid in openers:
            first = next((e for e in offered if key(e.card_id) == key(cid)), None)
            if first:
                keep.add(first.id)
        early = [e for e in offered if key(e.card_id) not in situational and self.cost(e) <= 2 and
                 (DraftAdvisor.features(self.card(e)).early or e.kind == "WEAPON" and e.num("ATK") > 0)]
        for entity in sorted(early, key=lambda e: (-e.num("ATK"), e.id)):
            if len(keep) >= 2 or any(key(e.card_id) == key(entity.card_id) and e.id in keep for e in offered):
                continue
            keep.add(entity.id)
        has_two = any(e.id in keep and self.cost(e) == 2 for e in early)
        followups = [e for e in offered if key(e.card_id) not in situational and self.cost(e) == 3 and DraftAdvisor.features(self.card(e)).body]
        if has_two and followups and len(keep) < 3:
            keep.add(max(followups, key=self.minion_value).id)
        if self.guide:
            kept_ids = {key(e.card_id) for e in offered if e.id in keep}
            for cid, partners in enablers.items():
                first = next((e for e in offered if key(e.card_id) == key(cid)), None)
                if first and any(key(partner) in kept_ids for partner in partners):
                    keep.add(first.id)
        if self.family == "broxigar":
            weapon = any(e.card_id == "TIME_444" and e.id in keep for e in hand)
            support = next((e for e in hand if (weapon and e.card_id in PORTALS)
                            or (not weapon and keep and e.card_id == "TIME_020t1")), None)
            if support:
                keep.add(support.id)
        elif not self.guide and early and len(keep) == 1:
            # A cheap draw that also develops a body can bridge an opening play.
            bridge = next((e for e in offered if self.cost(e) <= 2 and e.kind == "SPELL"
                           and "召唤" in self.text(e) and "抽一张牌" in self.text(e)), None)
            if bridge:
                keep.add(bridge.id)
        return [e.id for e in hand if e.id not in keep]

    def _arena_mulligan(self, state, hand):
        """Keep a playable opening curve, not constructed Demon Hunter card IDs."""
        keep = set()
        board_cards = [e for e in hand if DraftAdvisor.features(self.card(e)).body]
        # Prefer a real turn-two play. One extra early body can fill turn one or
        # enable a turn-four double-spell; do not retain a hand of tiny one-drops.
        early = sorted([e for e in board_cards if self.cost(e) <= 2],
                       key=lambda e: (self.cost(e) == 2, self.minion_value(e)), reverse=True)
        for entity in early[:2]:
            keep.add(entity.id)
        has_two = any(self.cost(e) == 2 and e.id in keep for e in hand)
        threes = [e for e in board_cards if self.cost(e) == 3]
        if has_two and threes:
            keep.add(max(threes, key=self.minion_value).id)
        coin = len(hand) >= 4 or any(e.num("COIN_CARD") or e.card_id == "GAME_005"
                                    for e in state.group(state.local_id, "HAND"))
        fours = [e for e in board_cards if self.cost(e) == 4]
        if coin and has_two and threes and fours:
            keep.add(max(fours, key=self.minion_value).id)
        # One cheap removal is useful alongside development; two removals alone
        # do not substitute for an opening board.
        removal = [e for e in hand if e.id not in keep and self.cost(e) <= 2
                   and DraftAdvisor.features(self.card(e)).removal]
        if (has_two or self.style == "control") and removal:
            keep.add(min(removal, key=self.cost).id)
        return [e.id for e in hand if e.id not in keep]

    def _attack_plan(self, state, options, defense_only=False):
        """Beam search of visible attacks, shields, taunts and retaliation only.

        It never asserts outcomes of secrets/deathrattles/random effects. A plan is a
        suggestion for the next click; the real client supplies the next legal set.
        """
        options = [o for o in options if not self._reversed_attack_healing(state.entity(o.entity_id), state)]
        if not options:
            return None
        me = state.local_id
        enemy_hero = self.hero(state, 3 - me)
        own_hero = self.hero(state, me)
        if not enemy_hero or not own_hero:
            return None
        all_entities = self.board(state, me) + self.board(state, 3 - me) + [own_hero, enemy_hero]
        if any(e.num("ASSEMBLED_MINION") and self._assembled_parts(e) is None for e in all_entities):
            return None
        base = {}
        for e in all_entities:
            base[e.id] = {"hp": self.effective_health(e), "atk": e.num("ATK"), "owner": e.controller,
                          "hero": e.kind == "HERO", "shield": self.mechanic(e, "DIVINE_SHIELD"),
                          "taunt": self.mechanic(e, "TAUNT"), "poison": self.mechanic(e, "POISONOUS"),
                          "immune": self.mechanic(e, "IMMUNE"), "immune_attack": self.mechanic(e, "IMMUNE_WHILE_ATTACKING"),
                          "value": self.minion_value(e), "deathrattle": self.mechanic(e, "DEATHRATTLE"),
                          "stealth": self.mechanic(e, "STEALTH"),
                          "damage_multiplier": self.damage_multiplier(e),
                          "rush_only": self.mechanic(e, "RUSH") and not self.mechanic(e, "CHARGE") and
                                       (e.num("JUST_PLAYED") or e.num("NUM_TURNS_IN_PLAY") == 0)}
        replaced_face = {e.id for e in self.board(state, me) if self._replaces_face_damage(e, enemy_hero)}
        replaced_enemy_face = {e.id for e in self.board(state, 3 - me) if self._replaces_face_damage(e, own_hero)}
        usable = {o.entity_id: max(1, (2 if self.mechanic(state.entity(o.entity_id), "WINDFURY") else 1)
                                  - state.entity(o.entity_id).num("NUM_ATTACKS_THIS_TURN")) for o in options}
        initial_allowed = {o.entity_id: set(o.targets) for o in options}
        ignore_taunt = any(e.card_id in ("CORE_BT_187", "BT_187") for e in self.board(state, me))
        initial_enemy_hp = base[enemy_hero.id]["hp"]
        initial_self_hp = base[own_hero.id]["hp"]
        face_weight = self._face_pressure() + .15
        under_threat = self._lethal_threat(state)
        enemy_weapon = self.weapon(state, 3 - me)
        enemy_hero_attack = max(enemy_hero.num("ATK"), enemy_weapon.num("ATK") if enemy_weapon else 0)
        if (self.mechanic(enemy_hero, "WINDFURY")
                or (enemy_weapon and self.mechanic(enemy_weapon, "WINDFURY"))):
            enemy_hero_attack *= 2

        def evaluate(board):
            if board[own_hero.id]["hp"] <= 0:
                return -100000
            if board[enemy_hero.id]["hp"] <= 0:
                return 100000 + board[own_hero.id]["hp"]
            value = (initial_enemy_hp - board[enemy_hero.id]["hp"]) * face_weight
            value -= (initial_self_hp - board[own_hero.id]["hp"]) * .7
            for eid, unit in board.items():
                if not unit["hero"] and unit["hp"] <= 0:
                    value += unit["value"] * (1 if unit["owner"] != me else -1)
            if under_threat:
                incoming = sum(e["atk"] for eid, e in board.items() if not e["hero"] and e["owner"] != me
                               and e["hp"] > 0 and eid not in replaced_enemy_face)
                protection = sum(e["hp"] / e["damage_multiplier"] for e in board.values() if not e["hero"] and e["owner"] == me and e["hp"] > 0 and e["taunt"])
                value -= incoming * 1.8
                if incoming >= board[own_hero.id]["hp"] + protection:
                    value -= 25
            if defense_only:
                incoming = enemy_hero_attack + sum(
                    unit["atk"] * (2 if self.mechanic(state.entity(eid), "WINDFURY") else 1)
                    for eid, unit in board.items()
                    if not unit["hero"] and unit["owner"] != me and unit["hp"] > 0 and eid not in replaced_enemy_face)
                # No taunt, healing, positive deathrattle or future draw credit.
                bounded_value = max(-1000, min(1000, value))
                return 10000 + bounded_value if incoming < board[own_hero.id]["hp"] else -10000 + bounded_value
            return value

        # score, board, attack-counts, path, uncertain deathrattle crossed
        beam = [(0.0, base, usable, [], False)]
        best = beam[0]
        for depth in range(min(4 if defense_only else 10, sum(usable.values()))):
            expanded = []
            for _, board, remaining, path, uncertain in beam:
                for source_id, uses in remaining.items():
                    source = board.get(source_id)
                    if uses <= 0 or not source or source["hp"] <= 0:
                        continue
                    taunts = [eid for eid, e in board.items() if e["owner"] != me and not e["hero"] and e["hp"] > 0 and e["taunt"]]
                    for target_id, target in board.items():
                        if target["owner"] == me or target["hp"] <= 0 or target["immune"] or target["stealth"]:
                            continue
                        if defense_only and (source["hero"] or target["hero"]):
                            continue
                        if (defense_only or not path) and target_id not in initial_allowed.get(source_id, set()):
                            continue
                        if taunts and not ignore_taunt and target_id not in taunts:
                            continue
                        # Newly summoned rush minions cannot hit face after removing taunt.
                        if target["hero"] and (source["rush_only"] or source_id in replaced_face):
                            continue
                        nxt = {key: dict(value) for key, value in board.items()}
                        a, b = nxt[source_id], nxt[target_id]
                        if b["shield"]:
                            b["shield"] = False
                        else:
                            b["hp"] -= a["atk"] * b["damage_multiplier"]
                            if a["poison"] and not b["hero"]:
                                b["hp"] = 0
                        if not a["immune"] and not a["immune_attack"] and b["atk"] > 0:
                            if a["shield"]:
                                a["shield"] = False
                            else:
                                a["hp"] -= b["atk"] * a["damage_multiplier"]
                                if b["poison"] and not a["hero"]:
                                    a["hp"] = 0
                        counts = dict(remaining); counts[source_id] -= 1
                        new_path = path + [(source_id, target_id)]
                        changed_uncertain = uncertain or (b["hp"] <= 0 and b["deathrattle"]) or (a["hp"] <= 0 and a["deathrattle"])
                        score = evaluate(nxt)
                        node = (score, nxt, counts, new_path, changed_uncertain)
                        expanded.append(node)
                        if score > best[0]:
                            best = node
            if not expanded:
                break
            expanded.sort(key=lambda item: item[0], reverse=True)
            beam = expanded[:60]
            if best[0] >= 100000:
                break
        if not best[3] or (defense_only and (best[0] <= 0 or best[4])):
            return None
        return best[3][0], best[0] >= 100000 and not best[4]
