"""Score the currently offered Black Empire powers against the public board."""

ABILITIES = {
    "BE_009": ("BE_009t1", "BE_009t2", "BE_009t3", "BE_009t4"),
    "BE_013": ("BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4"),
    "BE_017": ("BE_017t3", "BE_017t4", "BE_017t5", "BE_017t6"),
    "BE_784": ("BE_784t1", "BE_784t2", "BE_784t3", "BE_784t4"),
}
TARGETED = {"BE_009t2", "BE_013t3", "BE_017t4", "BE_017t6"}


def _damage(policy, target, state, amount):
    if (not target or target.zone != "PLAY" or target.kind not in ("HERO", "MINION")
            or target.controller != 3 - state.local_id or policy.dormant(target)
            or target.num("CANT_BE_DAMAGED") or policy.mechanic(target, "IMMUNE")):
        return -100, "该目标不能获得预期的敌方伤害"
    hit = policy.incoming_damage(target, amount)
    if target.kind == "HERO":
        if (hit >= policy.effective_health(target) > 0 and not state.group(target.controller, "SECRET")
                and not policy.weapon(state, target.controller) and not policy.board(state, target.controller)):
            return 1500, "古神能力的基础伤害足以结束对局"
        return hit * policy._face_pressure(), "按实际英雄生命与护甲评估伤害"
    value = policy._kill_value(target, state) if hit >= target.health > 0 else min(hit, target.health)
    return value, "按当前随从的生命、免疫和圣盾估值"


def ability_value(policy, source, ability, target, state):
    """The client supplies exhausted powers, legal targets, and the next action."""
    cid = ability.card_id
    me = state.local_id
    hand = state.group(me, "HAND")
    own = policy.board(state, me)
    enemy = policy.board(state, 3 - me)
    slots = max(0, 7 - sum(e.kind in ("MINION", "LOCATION") for e in state.group(me, "PLAY")))
    if cid == "BE_009t2":
        return _damage(policy, target, state, 10)
    if cid == "BE_009t4":
        remaining = policy.remaining_matching(state, lambda c: c.get("type") == "SPELL")
        if remaining == 0:
            return -8, "牌库中没有法术，保留这项尤格能力"
        possible = min(5, 1 if remaining is None else remaining)
        room = max(0, 10 - len(hand))
        return min(room, possible) * 3 - max(0, possible - room) * 5, f"按{possible}张潜在法术和{room}个手牌空位估值"
    if cid == "BE_009t1":
        spells = [e for e in hand if e.kind == "SPELL" and policy.cost(e) <= policy.mana(state)]
        return (max((4 + min(10, policy.cost(e) * 1.5) for e in spells), default=-5),
                "留给本回合能实际施放的法术，重复施放的随机结果待结算")
    if cid == "BE_009t3":
        spells = [e for e in hand if e.kind == "SPELL"]
        if any(policy.is_deck_core(e.card_id) for e in spells):
            return -6, "变形会失去手里的核心法术"
        return min(7, len(spells) * 2) - 1, "按手里可变形的法术数量估值，保留原费用"
    if cid == "BE_013t1":
        hero = policy.hero(state, 3 - me)
        if hero and not enemy:
            return _damage(policy, hero, state, 6)
        return 4, "敌方随从会分摊克苏恩的随机伤害，保留指定目标解牌"
    if cid == "BE_013t3":
        if not target or target.kind != "MINION" or policy._healing_reversed(state):
            return -100, "凝视需要可吸血的敌方随从"
        score, reason = _damage(policy, target, state, 5)
        hero = policy.hero(state, me)
        heal = min(hero.num("DAMAGE"), policy.incoming_damage(target, 5)) if hero and score >= 0 else 0
        return score + heal * 1.4, reason + "，按己方已损失的生命评估吸血"
    if cid == "BE_013t2":
        count = min(2, sum(e.id != source.id for e in own))
        return 6 * count - 1, f"有{count}个其他友方随从可以获得克苏恩增益"
    if cid == "BE_013t4":
        return min(2, slots) * (12 if policy._lethal_threat(state) else 6) - 1, "按实际场位召唤嘲讽挡住攻势"
    if cid == "BE_784t1":
        attackers = [e for e in enemy if e.num("ATK") > 0]
        if not attackers:
            return -4, "敌方场上没有可造成战斗伤害的随从"
        # Unknown attack order can kill Y'Shaarj before all minions fight.
        loss = 0 if policy.mechanic(source, "IMMUNE") else sum(e.num("ATK") for e in attackers)
        gain = min((min(source.num("ATK"), e.health) for e in attackers), default=0)
        return gain + min(8, len(attackers) * 2) - min(source.health, loss) * .65, "按被迫攻击的敌方随从与亚煞极承伤估值"
    if cid == "BE_784t2":
        return (13 + (3 if len(hand) < 10 else 0) if slots else -4), "为高费随从留场位，再检查能否收下手牌复制"
    if cid == "BE_784t3":
        pos = source.num("ZONE_POSITION")
        neighbors = [e for e in own if pos > 0 and e.num("ZONE_POSITION") > 0 and abs(e.num("ZONE_POSITION") - pos) == 1]
        return sum(e.num("ATK") + max(0, e.health) * .65 for e in neighbors) - 1, "按亚煞极实际相邻随从的身材估值"
    if cid == "BE_784t4":
        costs = [min(5, policy.cost(e)) for e in hand if 0 < policy.cost(e) <= policy.mana(state) + 5]
        return 2.5 * max(costs, default=0) - 1, "为当前手牌中能接上的高费牌保留减费"
    return -100, "尚无已核实的古神能力"
