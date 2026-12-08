"""Paladin opening hands, visible Aura state, and board-dependent play lines."""
from collections import Counter

from .cards import decode_deck


AURAS = {"JAIL_327", "END_011", "TIME_700", "CATA_480", "TIME_009t1", "TIME_009t2",
         "LEG_TTN_908", "TTN_908", "BE_146", "TTN_851", "TTN_854", "WW_341", "TOY_808",
         "VAC_922", "GDB_140"}
END_MINIONS = {"CATA_473", "CATA_474", "CATA_475", "BE_152"}
FLIGHT = {"CATA_479", "CATA_479t", "CATA_479t2"}
PURE_PAYOFFS = {"JAIL_035", "JAIL_328"}
SPECIAL_PLAYS = AURAS | END_MINIONS | FLIGHT | PURE_PAYOFFS | {
    "JAIL_516", "TLC_438", "TIME_019", "TIME_009", "LOOT_093", "ETC_318", "WW_051", "WW_336"}
BOARD_PLAYS = FLIGHT | END_MINIONS | {"JAIL_035", "TIME_019", "CATA_480", "TIME_700", "TIME_009t1", "TIME_009t2"}


def is_aura_card(card):
    # Immolation Aura and Deathweaver Aura are ordinary spells.
    return card.get("id") in AURAS or (
        card.get("type") == "SPELL" and card.get("name", "").endswith("光环")
        and (card.get("cardClass") == "PALADIN" or "PALADIN" in card.get("classes", ()))
        and "持续" in card.get("text", ""))


def starting_deck(cards, code):
    """Apply Commander Beatrix's one configured troop to the actual main deck."""
    decoded = code if isinstance(code, dict) else decode_deck(code)
    counts = Counter()
    for dbf, count in decoded["cards"]:
        counts[cards.by_dbf[dbf]["id"]] += count
    if counts["JAIL_397"] == 1:
        troops = [(cards.by_dbf.get(troop, {}), n) for troop, n, owner in decoded["sideboards"]
                  if cards.by_dbf.get(owner, {}).get("id") == "JAIL_397"]
        if len(troops) == 1:
            troop, n = troops[0]
            if n == 1 and troop.get("type") == "MINION" and troop.get("cost") == 2:
                counts[troop["id"]] += 10
    return counts


def active_auras(state, owner=None):
    # A Paladin Aura remains in SECRET while it is in effect. A copy in hand
    # or the graveyard never enables Manifested Timeways.
    return {e.card_id for e in state.group(owner or state.local_id, "SECRET")
            if e.num("PALADIN_AURA") or e.card_id in AURAS}


def manifest_active(entity, state):
    if "POWERED_UP" in entity.tags and entity.zone == "HAND":
        return bool(entity.num("POWERED_UP"))
    return bool(active_auras(state, entity.controller))


def remaining_targets(policy, state, eligible):
    return policy.remaining_copies(state, eligible)


def _board_slots(state, owner):
    return max(0, 7 - sum(e.kind in ("MINION", "LOCATION") for e in state.group(owner, "PLAY")))


def _recruit_pool(policy, state, costs):
    def eligible(card):
        return card.get("type") == "MINION" and card.get("cost") in costs

    count = policy.remaining_matching(state, eligible)
    if count is None:
        return sum(eligible(c) for c in policy.visible_deck_cards(state)), False
    return count, True


def _cheap_spell(card):
    return card.get("type") == "SPELL" and card.get("cost", 99) <= 2


def _fish_pool(policy, state):
    ramp = policy.remaining_matching(state, lambda c: c.get("id") == "END_011" and _cheap_spell(c))
    other = policy.remaining_matching(state, lambda c: c.get("id") != "END_011" and _cheap_spell(c))
    return ramp, other


def _pool_types(policy, state, predicate):
    ids = {cid for cid in policy.starting_deck or () if predicate(policy.cards.get(cid))}
    # The live cost of a revealed card can differ from its printed cost.
    ids.update(c["id"] for c in policy.visible_deck_cards(state) if predicate(c))
    counts = {}
    for cid in sorted({policy.cards.printing_key(i) for i in ids}):
        n = policy.remaining_matching(state, lambda c: policy.cards.same_printing(cid, c["id"]) and predicate(c))
        if n:
            counts[cid] = n
    return counts


def _fish_spell_value(policy, state, cid, slots, bodies, enemies):
    if cid == "END_011":
        return 9 if policy.mana(state) < 7 else 3
    if cid == "MEND_802":
        return 5 * min(2, max(0, slots - 1))
    if cid in ("BE_153", "BE_153t"):
        damage = (1 if cid == "BE_153" else 3) + policy.spell_power(state)
        damage_dealt = sum(min(policy.incoming_damage(e, damage), max(0, e.health)) for e in enemies)
        kills = sum(0 < e.health <= policy.incoming_damage(e, damage) for e in enemies)
        value = damage_dealt + 2 * kills
        if cid == "BE_153t" and policy._healing_reversed(state):
            value -= 2 * damage_dealt
        return value
    if policy.cards.same_printing(cid, "CORE_EX1_619"):
        # Equality also reduces the fish's own two health. It kills nothing on its own.
        return max(-7, min(6, sum(min(3, e.health - 1) for e in enemies)
                           - sum(min(3, e.health - 1) for e in bodies) - 1))
    if cid == "EDR_251":
        return 4 if len(state.group(state.local_id, "HAND")) < 10 else 1
    if cid in ("EX1_371", "CS2_087", "BE_152t"):
        return 3  # The fish is its own preferred legal target.
    if cid == "EX1_360":
        return 0  # Setting the fish's own attack to one achieves nothing.
    return 1  # The target and the outcome of other random casts are unresolved.


def _pure(policy, state, card):
    if "POWERED_UP" in card.tags and card.zone == "HAND":
        return bool(card.num("POWERED_UP"))
    return policy.remaining_matching(state, lambda c: c.get("cardClass") == "NEUTRAL"
                                     or not (c.get("cardClass") or c.get("classes"))) == 0


def mulligan(policy, state, hand):
    family = policy.family
    key = policy.cards.printing_key
    by_id = {}
    for e in hand:
        by_id.setdefault(key(e.card_id), e.id)
    if policy.guide:
        core = {key(cid) for cid in policy.guide.openers.split()} & by_id.keys()
    else:
        payoffs = {"pure-paladin": {"JAIL_035", "JAIL_327"}, "cta-paladin": {"LOOT_093"}}
        core = payoffs.get(family, set()) & by_id.keys()
    protector = key("CORE_ICC_038")
    coin = len(hand) == 4 or any(e.num("COIN_CARD") or e.card_id == "GAME_005" for e in state.group(state.local_id, "HAND"))
    # A replacement one- or two-drop can bridge the curve just as well. Keep
    # dependent cards below under their own rules, including a fish with no spell.
    bridge = None
    if not policy.deck_match or not policy.deck_match.main_exact:
        bodies = [e for e in hand if e.kind == "MINION" and 0 < policy.cost(e) <= 2 and e.num("ATK") > 0
                  and "休眠" not in policy.text(e) and "无法攻击" not in policy.text(e)
                  and key(e.card_id) not in {"TLC_438", "JAIL_328", "YOP_031"}]
        if bodies:
            bridge = key(min(bodies, key=lambda e: (policy.cost(e), -policy.minion_value(e), e.id)).card_id)
    if family == "holy-paladin":
        core = {"END_011", "MEND_802"} & by_id.keys()
        if bridge and not core:
            core.add(bridge)
        if "EDR_856" in by_id and (core or coin):
            core.add("EDR_856")  # Xavius is a four-drop: ramp or a bridge comes first.
        if not core and "BE_153" in by_id and policy.hero_class(state, 3 - state.local_id) in {"HUNTER", "DEMONHUNTER"}:
            core.add("BE_153")
    elif family == "cta-paladin":
        if "LOOT_093" in core and _recruit_pool(policy, state, (0, 1, 2))[0] < 3:
            core.discard("LOOT_093")
        if {"WW_051", "WW_336"} <= by_id.keys():
            core.update(("WW_051", "WW_336"))
        if bridge and not core & {protector, "AV_137", "FP1_017"}:
            core.add(bridge)
        early_body = core & {protector, "AV_137"} or (bridge in core and policy.cost(state.entity(by_id[bridge])) == 1)
        if early_body:
            if "YOP_031" in by_id:
                core.add("YOP_031")
            if "BAR_875" in by_id and policy.remaining_matching(state, lambda c: "SECRET" in c.get("mechanics", ())):
                core.add("BAR_875")
            if ((policy.study or not policy.guide) and "LOOT_093" not in core and "ETC_318" in by_id
                    and _recruit_pool(policy, state, (1,))[0] >= 2):
                core.add("ETC_318")
    else:
        pulls, _ = _recruit_pool(policy, state, (0, 1, 2))
        if pulls < 2:
            core.discard("JAIL_327")
        fish_ramps = False
        if "TLC_438" in by_id:
            core.discard("TLC_438")
            ramp, other = _fish_pool(policy, state)
            if ramp and other == 0:
                fish_ramps = True
                core.add("TLC_438")
                core.discard("END_011")
            elif ("END_011" not in by_id
                    and (ramp or other and remaining_targets(policy, state, {"MEND_802", "EDR_251", "EX1_371", "CS2_087"}))):
                core.add("TLC_438")
        if "TLC_438" not in core and "END_011" in by_id:
            core.add("END_011")
        if bridge and not core & {protector, "TLC_438", "END_011"}:
            core.add(bridge)
        if "JAIL_035" in core:
            # A neutral we plan to throw back will switch the payoffs off again.
            returned_neutral = any(policy.card(e).get("cardClass") == "NEUTRAL"
                                   and (key(e.card_id) not in core or by_id[key(e.card_id)] != e.id) for e in hand)
            if returned_neutral or not _pure(policy, state, state.entity(by_id["JAIL_035"])):
                core.discard("JAIL_035")
        ramping = fish_ramps or "END_011" in core
        early = bool(ramping or protector in core or bridge and bridge in core)
        if "CATA_479" in by_id and (early or coin and bool(core & {"JAIL_035", "JAIL_327"})):
            core.add("CATA_479")
        if "JAIL_035" in core and "JAIL_327" in core and not coin and not early:
            core.discard("JAIL_327")  # Find a play on one or two; the Sentry contests immediately.
        if ((policy.study or not policy.guide) and coin and pulls >= 2 and ramping and core & {"JAIL_035", "JAIL_327"}
                and "JAIL_516" in by_id and "CATA_479" not in core):
            core.add("JAIL_516")
        early_opponent = policy.hero_class(state, 3 - state.local_id) in {"DEMONHUNTER", "HUNTER", "PALADIN"}
        if not early and early_opponent:
            for possible in ("CATA_472", "JAIL_328"):
                if possible in by_id:
                    core.add(possible)
                    break
    keep = {by_id[cid] for cid in core}
    return [e.id for e in hand if e.id not in keep]


def play_value(policy, card, state):
    cid = card.card_id
    if cid not in SPECIAL_PLAYS or card.num("SILENCED"):
        return None
    me = state.local_id
    bodies = policy.board(state, me)
    slots = _board_slots(state, me)
    base = 5 + policy.minion_value(card) * .75 if card.kind == "MINION" else 0
    if card.kind == "MINION" and not slots:
        return -100, "场面没有随从空位"
    auras = active_auras(state)
    enemies = policy.board(state, 3 - me)
    ready = {o.entity_id for o in state.options if o.legal and o.targets}
    attackers = [e for e in bodies if e.id in ready and e.num("ATK") > 0]
    if cid == "WW_336":
        return policy._aoe_value(card, state)
    if cid == "WW_051":
        ours = min(3, slots)
        theirs = min(3, _board_slots(state, 3 - me))
        beam = next((e for e in state.group(me, "HAND") if e.card_id == "WW_336"), None)
        if beam:
            floor = 2 if any(e.card_id == "TTN_924" and not e.num("SILENCED") for e in bodies + enemies) else 0
            beam_cost = max(floor, policy.cost(beam) - theirs)
            if not ours and policy.cost(beam) <= policy.mana(state):
                return -8, "己方没有空位且可直接使用棱彩光束，保留决战"
            if policy.cost(card) + beam_cost <= policy.mana(state) and policy.damage(beam, state) >= 3:
                return ours * 6 + theirs * 2 + min(3, len(enemies)) * 2, "决战增加敌方随从，计入棱彩光束减费，结算后复核清场"
        return ours * (5 if enemies else 3) - theirs * 5, "按双边实际空位评估决战，本回合缺少可衔接的棱彩光束"
    if cid == "TIME_019":
        if manifest_active(card, state):
            sweep, _ = policy._aoe_value(card, state)
            return base + sweep, "光环已生效，时间流具象战吼对所有敌人造成3点伤害"
        return (base if policy._lethal_threat(state) else base - 6), "没有生效的光环，时间流具象仅按随从身材估值"
    if cid == "JAIL_035":
        extra = min(2, slots - 1) if _pure(policy, state, card) else 0
        return base + extra * (7 if enemies else 5), f"警戒哨卫按纯净条件和空位额外召唤{extra}个嘲讽"
    if cid == "ETC_318":
        count, bounded = _recruit_pool(policy, state, (1,))
        if not bounded and not count:
            return 0, "牌库里的一费随从尚未确认，保留布吉舞乐"
        finale = policy.cost(card) == policy.mana(state)
        summoned = min(slots, 2 + int(finale), count)
        pool = "最多拉出" if bounded else "按公开目标可拉出"
        return 7 * summoned - 2, f"布吉舞乐{pool}{summoned}个一费随从，当前{'可' if finale else '未'}触发压轴"
    if cid in ("JAIL_516", "LOOT_093", "JAIL_327"):
        count, bounded = _recruit_pool(policy, state, (0, 1, 2))
        capacity = slots - int(card.kind == "MINION")
        limit = {"JAIL_516": 2, "LOOT_093": 3, "JAIL_327": 1}[cid]
        pulls = min(limit, capacity, count)
        bonus = 4 if cid == "JAIL_516" and enemies else 0
        value = base + (7 + bonus) * pulls
        if cid == "JAIL_327":
            value += min(2, max(0, count - pulls)) * (3 if slots else 1)
            if pulls:
                value += 4
        timing = "在本回合结束时" if cid == "JAIL_327" else ""
        pool = "最多拉出" if bounded else "按公开目标可拉出"
        reason = (f"{card.name}{timing}{pool}{pulls}个低费随从，被召唤的随从不触发战吼"
                  if bounded or count else f"{card.name}的低费招募目标尚未确认")
        if cid != "JAIL_327":
            return value, reason
    elif cid == "TLC_438":
        ramp, other = _fish_pool(policy, state)
        if ramp and other == 0:
            return base + (9 if policy.mana(state) < 7 else 3), "紫色珍鳃鱼人站场，按牌库中仍可拉取的加速光环估值"
        if ramp is None or other is None:
            visible = sum(_cheap_spell(c) for c in policy.visible_deck_cards(state))
            if visible:
                return base + 1, f"已见{visible}张可施放的低费法术，其余候选尚未确认，鱼人随机施法"
            return base, "低费法术池尚未确认，按鱼人身材估值"
        if not (ramp or other):
            return base, "牌库已无可施放的低费法术，按鱼人身材估值"
        live = _pool_types(policy, state, _cheap_spell)
        values = sum(n * _fish_spell_value(policy, state, k, slots, bodies, enemies) for k, n in live.items())
        return base + values / max(1, sum(live.values())), "鱼人按剩余低费法术的份数和实际场面估值，随机施法尽可能以自身为目标"
    elif cid == "JAIL_328":
        if _pure(policy, state, card):
            return base + 2, "血色斗士当前满足纯净条件，减费资源在亡语结算后可用"
        return base, "血色斗士当前未确认纯净条件，按随从身材估值"
    elif cid in FLIGHT:
        summons = min(2, slots) if cid != "CATA_479t2" else 0
        buffs = cid != "CATA_479t"
        unshielded = sum(not policy.mechanic(e, "DIVINE_SHIELD") for e in bodies)
        value = summons * 7 + (len(bodies) + summons + 2.4 * (unshielded + summons) + 2 * len(attackers) if buffs else 0)
        return value - 1, f"飞龙机动当前形态可召唤{summons}条幼龙，" + ("先给能攻击的随从加攻和圣盾" if buffs else "此半张只召唤")
    elif cid in END_MINIONS:
        repeats = 2 if "CATA_480" in auras else 1
        if cid == "CATA_475":
            value = 0
            for enemy in enemies:
                hits = repeats - int(policy.mechanic(enemy, "DIVINE_SHIELD"))
                per_hit = 0 if policy.mechanic(enemy, "IMMUNE") else 2 * policy.damage_multiplier(enemy)
                damage = max(0, hits) * per_hit
                value += policy._kill_value(enemy, state) if damage >= enemy.health > 0 else min(damage, enemy.health) * .7
            return base + value + repeats * 1.5, f"破鳞盾卫在回合结束时分{repeats}次结算，每次对所有敌人造成2点伤害"
        if cid == "CATA_473":
            shielded = sum(policy.mechanic(e, "DIVINE_SHIELD") for e in bodies)
            return base + (len(bodies) + 1) * (2 if repeats == 1 else 5) + 2 * shielded, "按己方场面和沙怒光环计算回合结束的圣盾与身材增益"
        if cid == "BE_152":
            return base + 2 * min(repeats, 11 - len(state.group(me, "HAND"))), "太阳舞者按回合结束的触发次数和手牌空位获取祝福"
        return base + 2.5 * min(repeats, 11 - len(state.group(me, "HAND"))), "按回合结束时的可用手牌空间估值减费神圣法术"
    elif cid == "TIME_009":
        total = policy.remaining_matching(state, is_aura_card)
        capacity = max(0, 5 - len(state.group(me, "SECRET")))
        if total is None:
            seen = {policy.cards.printing_key(c["id"]) for c in policy.visible_deck_cards(state) if is_aura_card(c)}
            if seen:
                return base + min(len(seen), capacity) * 4, f"格尔宾已见{len(seen)}种不同光环，其余候选尚未确认"
            return base, "格尔宾的牌库光环尚未确认，按随从身材估值"
        available = min(len(_pool_types(policy, state, is_aura_card)), total)
        return base + min(available, capacity) * 4, f"格尔宾按牌库中仍可能存在的{available}种不同光环与可用光环位估值"
    elif cid == "CATA_480":
        engines = [e for e in bodies if e.card_id in END_MINIONS and not e.num("SILENCED")]
        value = 15 * len(engines) if cid not in auras else int(bool(engines))
        reason = f"沙怒光环可重复{len(engines)}个随从的回合结束效果"
    elif cid == "END_011":
        value, reason = (11 if policy.mana(state) < 7 else 2), "加速光环从下个回合开始提供临时法力"
    elif cid == "TIME_700":
        value, reason = (15 if slots else 3), "时序光环在回合结束时需要空位召唤嘲讽龙"
    elif cid == "TIME_009t1":
        healed = sum(min(4, e.num("DAMAGE")) for e in bodies + state.group(me, "PLAY", "HERO"))
        value, reason = (1 + healed if not policy._healing_reversed(state) else -15), "侏儒光环按己方实际受伤量和治疗状态估值"
    elif cid == "TIME_009t2":
        value, reason = (11 if bodies else 2), "梅卡托克的光环需要回合结束时场上有随从"
    elif cid in ("LEG_TTN_908", "TTN_908"):
        value, reason = 3 + len(attackers) * 7, "先部署十字军光环，再让能攻击的随从触发增益"
    else:
        return None
    if not auras and slots and card.kind == "SPELL":
        manifest = next((state.entities.get(o.entity_id) for o in state.options if o.legal and o.entity_id
                         and state.entity(o.entity_id).card_id == "TIME_019" and state.entity(o.entity_id).zone == "HAND"), None)
        if manifest and not manifest.num("SILENCED") and policy.cost(card) + policy.cost(manifest) <= policy.mana(state):
            victim = policy.hero(state, 3 - me)
            kills = sum(0 < e.health <= policy.incoming_damage(e, 3) for e in enemies)
            lethal = victim and 0 < policy.effective_health(victim) <= policy.incoming_damage(victim, 3)
            if kills or lethal:
                value += 10 + 5 * kills + (80 if lethal else 0)
                reason += "，本回合费用足够先挂光环再用时间流具象"
    return value, reason


def _paladin_minion(policy, entity):
    card = policy.card(entity)
    if "PALADIN" in card.get("classes", ()):
        return True
    hero_class = entity.tags.get("CLASS")
    if hero_class and hero_class not in ("INVALID", "0"):
        return hero_class in ("PALADIN", "5")
    if card.get("cardClass") or card.get("classes"):
        return card.get("cardClass") == "PALADIN"
    return None


def _vama_value(policy, card, state):
    me = state.local_id
    score = 5 + policy.minion_value(card) * .75
    enemy_count = own_count = 0
    for owner in (me, 3 - me):
        for victim in policy.board(state, owner):
            paladin = _paladin_minion(policy, victim)
            if paladin or victim.num("CANT_BE_DESTROYED"):
                continue
            # Unknown friendly bodies can be lost. Unknown enemy identities
            # cannot establish a successful clear. Divine Shield prevents damage only.
            if owner != me and paladin is None:
                continue
            value = policy.minion_value(victim)
            if owner == me:
                score -= value
                own_count += 1
            else:
                if policy.mechanic(victim, "DEATHRATTLE") or policy.mechanic(victim, "REBORN"):
                    value *= .55  # The board after the death trigger is unresolved.
                score += value
                enemy_count += 1
    if not enemy_count and not policy._lethal_threat(state):
        score -= 15
    return score, f"瓦玛按随从职业清场，已确认可消灭敌方{enemy_count}个，己方最多损失{own_count}个"


def _halls_value(policy, state, slots):
    if policy._healing_reversed(state):
        return -1000, "治疗转伤时保留起源大厅"
    me = state.local_id
    enemy = policy.hero(state, 3 - me)
    alone = not policy.board(state, 3 - me)
    if (alone and enemy and not state.group(3 - me, "SECRET") and not policy.weapon(state, 3 - me)
            and 0 < policy.effective_health(enemy) <= policy.incoming_damage(enemy, 8)):
        return 1400, "对方场上只有英雄，起源大厅的8点分摊伤害足以终结"
    own = policy.hero(state, me)
    healing = min(8, own.num("DAMAGE")) if own else 0
    damage_value = 0 if alone and enemy and policy.incoming_damage(enemy, 8) == 0 else 5
    if not damage_value:
        healing = 0
    return (8 if slots else 0) + damage_value + healing * .8, "起源大厅按可用场位和受伤血量估值，随机分摊按结算结果追击"


def ladder_play_value(policy, card, state):
    """Card-specific decisions in a recognized constructed Paladin deck."""
    cid = card.card_id
    if cid not in {"JAIL_035", "JAIL_327", "JAIL_118", "BE_146", "BE_183", "EDR_259", "ETC_318"}:
        return None
    if card.num("SILENCED") or card.zone != "HAND" or card.controller != state.local_id:
        return None
    slots = _board_slots(state, state.local_id)
    if card.kind == "MINION" and not slots:
        return -100, "没有随从空位"
    family = policy.family
    if cid in ("JAIL_035", "JAIL_327") and family == "pure-paladin" and policy.paladin_deck:
        value, reason = play_value(policy, card, state)
        danger = policy._lethal_threat(state)
        if cid == "JAIL_035" and danger and policy.mechanic(card, "TAUNT"):
            return value + 12, reason + "，对方场攻威胁英雄，优先留下嘲讽"
        if cid == "JAIL_327" and not danger and slots >= 2 and not policy.board(state, 3 - state.local_id):
            if _recruit_pool(policy, state, (0, 1, 2))[0] >= 3 and "JAIL_327" not in active_auras(state):
                return value + 8, reason + "，对方空场，按已知牌表仍有三轮拉取空间"
        return value, reason
    if cid == "JAIL_118":
        return _vama_value(policy, card, state)
    if cid == "BE_183":
        return _halls_value(policy, state, slots)
    if cid == "EDR_259":
        spells = [e for e in state.group(state.local_id, "HAND") if e.kind == "SPELL"]
        if not spells or len(state.group(state.local_id, "SECRET")) >= 5:
            return None
        highest_cost = max(policy.cost(e) for e in spells)
        if {e.card_id for e in spells if policy.cost(e) == highest_cost} == {"BE_183"}:
            value, reason = _halls_value(policy, state, slots - 1)
            if value < 0 or value >= 1000:
                return value, "乌索尔施放手中最高费的起源大厅。" + reason
            return value + 8 + policy.minion_value(card) * .6, "乌索尔可将手中最高费的起源大厅变为三回合光环并立即施放"
    if cid == "BE_146":
        in_hand = any(e.id != card.id and policy.card(e).get("spellSchool") == "HOLY"
                      for e in state.group(state.local_id, "HAND"))
        if not in_hand and policy.remaining_matching(state, lambda c: c.get("spellSchool") == "HOLY") == 0:
            return -6, "手中和牌库都没有可触发誓缚光环的神圣法术"
        return (3 if slots else -6), "誓缚光环需要后续神圣法术和召唤空位"
    if cid == "ETC_318":
        return play_value(policy, card, state)
    return None


# Number of board slots consumed by the audited Holy spell before the
# Oathbound Aura trigger resolves. A future end-of-turn summon consumes none now.
HOLY_SUMMONS = {
    "EDR_251": 0, "BE_153": 0, "BE_153t": 0, "CORE_EX1_619": 0, "EX1_619": 0,
    "END_011": 0, "TTN_851": 0, "CORE_CS2_093": 0, "CS2_093": 0, "TIME_700": 0,
    "MEND_802": 2, "BE_183": 1, "CATA_479": 2, "CATA_479t": 2, "CATA_479t2": 0,
    "BE_152t": 0, "EX1_371": 0, "CS2_087": 0, "CS2_089": 0,
}


def sequence_ladder(policy, state, candidates):
    ordinary = [a for a in candidates if a.kind == "play" and a.sub_index < 0 and 0 < a.score < 100]
    me = state.local_id
    slots, mana = _board_slots(state, me), policy.mana(state)
    vama = next((a for a in ordinary if state.entity(a.source).card_id == "JAIL_118"), None)
    if vama and not state.group(3 - me, "SECRET"):
        for action in candidates:
            if action.kind != "attack" or not 0 < action.score < 100:
                continue
            attacker, target = state.entity(action.source), state.entity(action.target)
            if (target.kind == "HERO" and attacker.kind == "MINION" and not attacker.num("CANT_BE_DESTROYED")
                    and _paladin_minion(policy, attacker) is False):
                action.score = max(action.score, vama.score + 1)
                action.reason += "，先使用非圣骑士随从的攻击，再让瓦玛清场"
    if policy.family == "cta-paladin" and policy.paladin_deck:
        crusader = next((a for a in ordinary if state.entity(a.source).card_id in {"LEG_TTN_908", "TTN_908"}), None)
        if crusader:
            for action in candidates:
                if action.kind != "attack" or not 0 < action.score < 100:
                    continue
                attacker, target = state.entity(action.source), state.entity(action.target)
                if attacker.kind != "MINION":
                    continue
                attack = attacker.num("ATK")
                if (target.kind == "HERO" or
                        policy.incoming_damage(target, attack) < target.health <= policy.incoming_damage(target, attack + 2)):
                    crusader.score = max(crusader.score, action.score + 1)
                    crusader.reason = "先部署十字军光环，再让随从出手"
                    if policy.mechanic(attacker, "WINDFURY") or policy.mechanic(attacker, "MEGA_WINDFURY"):
                        crusader.reason += "，风怒的每一次攻击均可触发"
        dance = next((a for a in ordinary if state.entity(a.source).card_id == "ETC_318"), None)
        if not dance or slots < 3 or _recruit_pool(policy, state, (1,))[0] < 3:
            return
        left = mana - policy.cost(state.entity(dance.source))
        if left <= 0:
            return
        for action in ordinary:
            card = state.entity(action.source)
            if (policy.cost(card) == left and card.card_id in {"DMF_236", "GIL_903", "EX1_136"}
                    and not policy._lethal_threat(state)):
                action.score = max(action.score, dance.score + 1)
                action.reason += "，先使用奥秘，再以布吉舞乐压轴拉第三个一费随从"
        return
    aura = next((a for a in ordinary if state.entity(a.source).card_id == "BE_146"), None)
    active = "BE_146" in active_auras(state)
    if not active and (not aura or policy._lethal_threat(state)):
        return
    for action in ordinary:
        spell = state.entity(action.source)
        cost = policy.cost(spell)
        if (spell.card_id not in HOLY_SUMMONS or policy.card(spell).get("spellSchool") != "HOLY"
                or cost <= 0 or slots <= HOLY_SUMMONS[spell.card_id]):
            continue
        if active:
            action.score += 3 + 1.5 * min(cost, 8)
            action.reason += "，已有誓缚光环且有空位，神圣法术结算后可再召唤圣盾士兵"
        elif policy.cost(state.entity(aura.source)) + cost <= mana and action.score + 1 > aura.score:
            aura.score = action.score + 1
            aura.reason = f"先施放誓缚光环，剩余法力足够接{spell.name}并召唤圣盾士兵"


def sequence_maul(policy, state, candidates):
    """Use the last charge after deploying a trigger when the alternative is a face swing."""
    weapon = policy.weapon(state, state.local_id)
    if not weapon or weapon.card_id != "CATA_472" or weapon.num("SILENCED"):
        return
    if (weapon.num("DURABILITY") or weapon.num("HEALTH")) - weapon.num("DAMAGE") != 1:
        return
    hero = policy.hero(state, state.local_id)
    swings = [a for a in candidates if a.kind == "attack" and hero and a.source == hero.id
              and state.entity(a.target).kind == "HERO" and 0 < a.score < 100]
    engines = [a for a in candidates if a.kind == "play" and state.entity(a.source).card_id in END_MINIONS
               and not state.entity(a.source).num("SILENCED") and 0 < a.score < 100]
    if swings and engines:
        engine = max(engines, key=lambda a: a.score)
        engine.score = max(engine.score, max(a.score for a in swings) + 1)
        engine.reason += "，先留下回合结束随从，再用灵感之槌最后一次攻击触发亡语"


def sequence_flight(policy, state, candidates):
    hand = state.group(state.local_id, "HAND")
    for left, middle, right in zip(hand, hand[1:], hand[2:]):
        if ({left.card_id, right.card_id} != {"CATA_479t", "CATA_479t2"}
                or not left.num("CREATOR") or left.num("CREATOR") != right.num("CREATOR")
                or right.num("ZONE_POSITION") - left.num("ZONE_POSITION") != 2):
            continue
        if policy.cost(middle) + max(policy.cost(left), policy.cost(right)) > policy.mana(state):
            continue
        halves = [a.score for a in candidates if a.kind == "play" and a.source in (left.id, right.id) and 0 < a.score < 100]
        plays = [a for a in candidates if a.kind == "play" and a.source == middle.id and 0 < a.score < 100]
        slots = _board_slots(state, state.local_id)
        if halves and plays and slots > int(middle.kind in ("MINION", "LOCATION")):
            first = max(plays, key=lambda a: a.score)
            first.score = max(first.score, max(halves) + 1)
            first.reason += "，打出两块同源飞龙机动之间的牌，让两半相邻重组"
