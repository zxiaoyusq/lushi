"""Visible play lines from the Standard Constructed lists reviewed on 2026-12-01."""
from __future__ import annotations

from itertools import combinations


def _own_card(policy, card, state, zone, hero=None):
    owner = policy.hero_class(state, state.local_id)
    printed = hero or policy.card(card).get("cardClass")
    return (state.game_type in ("GT_RANKED", "GT_CASUAL") and state.format_type == "FT_STANDARD"
            and state.local_id in (1, 2) and card.controller == state.local_id and card.zone == zone
            and not card.num("SILENCED") and not card.num("ASSEMBLED_MINION")
            and bool(owner) and printed in (owner, "NEUTRAL"))


def _slots(state):
    return max(0, 7 - sum(e.kind in ("LOCATION", "MINION") for e in state.group(state.local_id, "PLAY")))


def _body(policy, card):
    return 5 + .75 * policy.minion_value(card)


def _tribe(policy, entity, tribe):
    data = policy.card(entity)
    races = set(data.get("races", ())) | {data.get("race"), entity.tags.get("CARDRACE")}
    return bool(races & {tribe, "ALL"})


def _minion(card):
    return card.get("type") == "MINION"


def _spell(card):
    return card.get("type") == "SPELL"


def _zero_attack(card):
    return _minion(card) and card.get("attack") == 0


def _tutor_count(policy, state, predicate, maximum):
    remaining = policy.remaining_matching(state, predicate)
    # A partial log gives no basis to value several unseen hits.
    return min(maximum, 1 if remaining is None else remaining)


def _curator_draws(policy, state):
    tribes = ("BEAST", "DRAGON", "MURLOC")
    limit = len(tribes)
    observed = False
    # A single Amalgam cannot be drawn as two tribes. Each subset needs a
    # distinct card per draw, including mixtures of single- and dual-tribes.
    for size in range(1, len(tribes) + 1):
        for group in combinations(tribes, size):
            eligible = set(group) | {"ALL"}
            remaining = policy.remaining_matching(state, lambda c: _minion(c) and
                bool(eligible.intersection(c.get("races", ())) or c.get("race") in eligible))
            if remaining is not None:
                observed = True
                limit = min(limit, remaining + len(tribes) - size)
    return limit if observed else 1


def _tutor_minion(policy, card, state):
    if card.card_id in ("CORE_KAR_061", "KAR_061"):
        count = _curator_draws(policy, state)
    else:
        predicate = _zero_attack if card.card_id == "DINO_411" else _minion
        count = _tutor_count(policy, state, predicate, 1)
    value = _body(policy, card) + policy._draw_value(state, count, targeted=True)
    if card.card_id == "EDR_856" and count:
        value += 3  # Choice plus the selected minion's Dark Gift.
    return value, f"保留随从当前的站场价值，战吼按牌库中最多{count}个合格目标估值"


def _lethal_recipe(policy, card, state):
    count = _tutor_count(policy, state, _minion, 2)
    if not count:
        return -14, "牌库中没有可供致命配方抽取的随从"
    player = state.entities.get(state.players.get(state.local_id))
    retained = min(count, 11 - len(state.group(state.local_id, "HAND")))
    buff = 4 * max(0, retained) if player and player.num("RESOURCES") >= 10 else 0
    return policy._draw_value(state, count, targeted=True) + buff, f"致命配方至多抽{count}张随从，按能收下的牌计算十水晶强化"


def _arrival(policy, card, state):
    minions = card.card_id == "BE_EVENT_100"
    allowed = "MINION" if minions else "SPELL"
    count = _tutor_count(policy, state, _minion if minions else _spell, 2)
    mana = policy.mana(state)
    player = state.entities.get(state.players.get(state.local_id))
    crystals = max(0, player.num("RESOURCES") - player.num("OVERLOAD_LOCKED")) if player else mana
    after_cast = max(0, mana - policy.cost(card))
    refresh = min(5 if minions else 6, max(0, crystals - after_cast))
    after_refresh = after_cast + refresh
    hand = state.group(state.local_id, "HAND")
    unlocks = any(e.id != card.id and e.kind == allowed and mana < policy.cost(e) <= after_refresh
                  and (not minions or _slots(state)) for e in hand)
    # Full-price refresh often just repays the casting cost. Without a draw or
    # an actual newly affordable play, it only locks the other card types out.
    if not count and not unlocks:
        return -14, "定向抽牌没有目标，复原法力也无法接上新的手牌"
    value = policy._draw_value(state, count, targeted=True) + (3 + after_refresh - mana if unlocks else 0)
    legal = {o.entity_id for o in state.options if o.legal}
    if any(e.id in legal and e.id != card.id and e.kind != allowed for e in hand):
        value -= 3
    return value, f"至多抽{count}张目标牌，复原后有{after_refresh}点可用法力，随后只能使用{'随从' if minions else '法术'}"


def _spawn_of_cthun(policy, card, state):
    # The English 37.0 card text checks the STARTING deck. A drawn or already
    # played C'Thun qualifies; shuffling a generated one in later does not.
    base = _body(policy, card)
    if policy.starting_deck is None:
        return base, "起始牌表未知，保守评估克苏恩的子嗣本体"
    if not policy.starting_deck.get("BE_013"):
        return base, "起始牌表没有帝国之眼，按子嗣的实际身材出牌"
    return base + 8, "帝国之眼在起始牌表中，子嗣的战吼可以选择一项能力"


def _blood_fiend(policy, card, state):
    player = state.entities.get(state.players.get(state.local_id))
    corpses = max(0, min(4, player.num("CORPSES"))) if player else 0
    value = _body(policy, card) - corpses * .65
    ready = {o.entity_id for o in state.options if o.legal and o.targets and not o.subs}
    for owner in (state.local_id, 3 - state.local_id):
        for body in policy.board(state, owner):
            if policy.mechanic(body, "IMMUNE") or not corpses:
                continue
            enemy = owner != state.local_id
            shield = policy.mechanic(body, "DIVINE_SHIELD")
            # The printed rule supplies the total. Without a recorded shielded
            # resolution, count only a shield break on opponents and allow for
            # the larger possible loss on allies.
            amount = 0 if enemy and shield else corpses - int(shield)
            damage = amount * policy.damage_multiplier(body)
            impact = min(damage, body.health) * .65 + (1.6 if shield else 0)
            if damage >= body.health > 0:
                impact = policy._kill_value(body, state) if enemy else policy.minion_value(body)
                if enemy and (policy.mechanic(body, "REBORN") or policy.mechanic(body, "DEATHRATTLE")):
                    impact *= .6
                if not enemy and body.id in ready:
                    impact += body.num("ATK") * 1.8
            value += impact if enemy else -impact
    return value, f"鲜血邪魔可消耗{corpses}份残骸，按双方场面估值，敌方圣盾只计破盾"


def _sigil(policy, card, state):
    danger = policy._lethal_threat(state)
    if card.card_id == "CATA_528":
        if not _slots(state):
            return -4, "己方场上已满，海洋咒符召唤需要留出空位"
        return (1 if danger else 11), "下个己方回合才召唤嘲讽纳迦，本回合需要另外防守"
    return (1 if danger else 9), "燃薪咒符在下个己方回合才随机分配伤害，当前不能用它补刀"


def _outcast_target(policy, source, target, state):
    if target.zone != "PLAY" or target.kind not in ("HERO", "MINION") or policy.dormant(target):
        return -100, "只评估在场角色"
    if target.controller != 3 - state.local_id:
        return -100, "优先将宇宙具象的伤害留给敌方"
    hand = state.group(state.local_id, "HAND")
    positions = [e.num("ZONE_POSITION") for e in hand]
    ordered = positions == list(range(1, len(hand) + 1))
    outcast = bool(hand and (len(hand) == 1 or ordered) and source.id in (hand[0].id, hand[-1].id))
    if "POWERED_UP" in source.tags:
        outcast = source.num("POWERED_UP") == 1
    hits = 1 + int(outcast)
    if policy.mechanic(target, "IMMUNE"):
        return -8, "敌方目标免疫，防止浪费流放伤害"
    shield = policy.mechanic(target, "DIVINE_SHIELD")
    damage = (hits - int(shield)) * (2 + policy.spell_power(state)) * policy.damage_multiplier(target)
    reason = f"宇宙具象按{hits}次伤害结算，第一段会先消耗目标的圣盾" if shield else f"宇宙具象按{hits}次伤害结算"
    if target.kind == "HERO":
        if damage >= policy.effective_health(target) > 0:
            return 1500, reason + "，当前伤害可以击败敌方英雄"
        return damage * policy._face_pressure() + int(shield), reason
    if damage >= target.health > 0:
        return policy._kill_value(target, state), reason + "，可以移除当前随从"
    return min(damage, target.health) * .7 + 2 * int(shield), reason


def _beast_buff(policy, card, state):
    hand = state.group(state.local_id, "HAND")
    beasts = [e for e in hand if e.id != card.id and e.kind == "MINION" and _tribe(policy, e, "BEAST")]
    count = _tutor_count(policy, state, _minion, 1)
    if not count and not beasts:
        return -14, "手中没有可强化的野兽，牌库中也没有可抽取的随从"
    draw = policy._draw_value(state, count, targeted=True)
    value = 1 + draw + 4 * len(beasts)
    if any(e.card_id == "BE_855" for e in beasts) and policy._ready_hero(state):
        value += 2  # Ancient bear's Battlecry uses its current attack.
    return value, f"按最多{count}张可抽的随从和手中{len(beasts)}张可强化的野兽估值"


def _bombardment(policy, card, state):
    mech = any(_tribe(policy, e, "MECHANICAL") for e in policy.board(state, state.local_id))
    hits = 1 + int(mech)
    enemies = policy.board(state, 3 - state.local_id)
    enemy_hero = policy.hero(state, 3 - state.local_id)
    defended = any(policy.mechanic(e, "DEATHRATTLE") or policy.mechanic(e, "REBORN") for e in enemies)
    removals = sorted(policy._kill_value(e, state) * (.55 if policy.mechanic(e, "REBORN") or
                      policy.mechanic(e, "DEATHRATTLE") else 1) for e in enemies)
    # A death can refill the random pool. Only count the weakest initial victim
    # when later hits may go into a newly spawned token.
    value = sum(removals[:1 if defended else hits])
    face = 0
    if enemy_hero and not policy.mechanic(enemy_hero, "IMMUNE"):
        packets = max(0, hits - int(policy.mechanic(enemy_hero, "DIVINE_SHIELD")))
        face = packets * (3 + policy.spell_power(state)) * policy.damage_multiplier(enemy_hero)
        value += face * (1.7 if policy.effective_health(enemy_hero) <= 12 else 1.0)
    why = f"轰炸按在场机械结算{hits}次，对随机消灭的随从按较低收益估值"
    # With minions present their death can change the state before face damage.
    if (not enemies and enemy_hero and face >= policy.effective_health(enemy_hero) > 0
            and not state.group(3 - state.local_id, "SECRET")):
        return 1400, why + "，敌方空场时直伤足以结束对局"
    return value - 2, why


def _wand(policy, card, state):
    hand = state.group(state.local_id, "HAND")
    if card.card_id == "JAIL_312":
        gained = min(3, max(0, 11 - len(hand)))
        discount = any(e.card_id == "TLC_364" for e in hand)
        return 1 + gained * (4.3 if discount else 3), f"私藏魔杖有空间获取{gained}张飞弹，先备好后续直伤"
    # These are generated cards in our own hand. Copies and cards discovered
    # from our deck are assessed only when a creator is publicly recorded.
    eligible = [e for e in hand if e.id != card.id and policy.cost(e) > 0
                and (e.num("CREATOR") or e.num("DISPLAYED_CREATOR"))]
    savings = len(eligible)
    return (savings * 4.2 - 3 if savings else -12), f"时空之门的故事可为手中{len(eligible)}张已确认的套牌外卡牌减费"


def _quest(policy, card, state):
    if policy._lethal_threat(state):
        return 2, "先处理当前场面的致命压力，再开始任务"
    schools = {policy.card(e).get("spellSchool") for e in state.group(state.local_id, "HAND") if e.id != card.id}
    return (32 if schools & {"HOLY", "SHADOW"} else 20), "先挂寻求平衡，让后续神圣和暗影法术计入任务"


def _haunter_target(policy, source, target, state):
    if target.controller != state.local_id or target.zone != "PLAY" or target.kind != "MINION" or policy.dormant(target):
        return -100, "捉鬼专家只强化己方场上随从"
    if policy.mechanic(target, "REBORN"):
        if _slots(state) < 2:
            return -3, "捉鬼专家本体占用最后一个空位，复生随从的复制无法进场"
        return policy.minion_value(target) * .8 + 3, "目标已有复生，留出空位直接召唤复制"
    deathrattle = policy.mechanic(target, "DEATHRATTLE")
    value = 2 + target.num("ATK") * .7 + 4 * int(deathrattle) + 2 * int(policy.mechanic(target, "TAUNT"))
    if target.card_id == "JAIL_912" and deathrattle:
        value += 5
    return value, "让高价值亡语或嘲讽随从获得复生，死亡后仍可继续限制对手"


def _sentence(policy, card, state):
    if policy._healing_reversed(state):
        return -40, "当前治疗会造成伤害，保留可能触发治疗亡语的不死徒刑"
    shadow_quest = next((e for e in state.group(state.local_id, "SECRET") if e.card_id == "TLC_817t2"), None)
    finishes = bool(shadow_quest and shadow_quest.num("QUEST_PROGRESS") == 5)
    player = state.entities.get(state.players.get(state.local_id))
    if player and player.tags.get("NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_GAME") == "0":
        return (9 if finishes else -12), "尚无友方随从死亡，只有完成暗影任务才提前施放"
    pool = [e for e in state.group(state.local_id, "GRAVEYARD", "MINION") if policy.mechanic(e, "DEATHRATTLE")]
    # Discards also go to the graveyard. Positive time spent in play supplies
    # evidence for a payoff, not proof of the complete or current random pool.
    values = []
    for body in pool:
        benefit = 0
        if body.num("NUM_TURNS_IN_PLAY") > 0:
            if body.card_id == "JAIL_912":
                hero = policy.hero(state, state.local_id)
                benefit = (6 if _slots(state) else 0) + min(6, hero.num("DAMAGE") if hero else 0)
            elif body.card_id in ("TLC_817t4", "TLC_817t5"):
                benefit = 5
        values.append(benefit)
    score = sum(values) / len(values) if values and any(values) else -6
    if finishes:
        score = max(9, score + 5)
    return score, "按墓地中有上场记录的亡语和已公开的暗影任务进度估值"


def _aya(policy, card, state):
    hand = state.group(state.local_id, "HAND")
    retained = min(3, max(0, 11 - len(hand)))
    value = _body(policy, card) + retained * 3
    dagger = any(e.card_id == "JAIL_503" and policy.cost(e) > 0 for e in hand)
    if dagger:
        value += min(retained, 2) * 2
    reason = f"艾雅升级幸运币，此时能收下{retained}张"
    return value, reason + ("，并能给手中的黑掌链镖减费" if dagger else "")


_AYA_COINS = {"GAME_005", "JAIL_504t", "JAIL_504t2", "JAIL_504t3"}


def _aya_coin(policy, card, state):
    hand = state.group(state.local_id, "HAND")
    dagger = any(e.card_id == "JAIL_503" for e in hand)
    if not dagger and card.card_id == "GAME_005":
        return None
    mana = policy.mana(state)
    unlocks = any(e.card_id != "JAIL_503" and policy.cost(e) == mana + 1
                  and (e.kind == "WEAPON" or e.kind in ("MINION", "LOCATION") and _slots(state)) for e in hand)
    value = 12 if unlocks and mana < 10 else -4
    if dagger:
        value -= 3
    if card.card_id == "JAIL_504t" and _slots(state):
        value += 8
    elif card.card_id == "JAIL_504t2":
        enemies = policy.board(state, 3 - state.local_id)
        if enemies:
            gains = []
            for target in enemies:
                damage = policy.incoming_damage(target, 2 + policy.spell_power(state))
                gains.append(policy._kill_value(target, state) if damage >= target.health > 0
                             else min(damage, target.health) + int(policy.mechanic(target, "DIVINE_SHIELD")))
            value += min(gains)
    elif card.card_id == "JAIL_504t3":
        value += 6
    return value, "按幸运币的额外效果和能衔接的牌估值，打出一枚也会减少链镖的优惠"


def _security_bot(policy, card, state):
    allies = policy.board(state, state.local_id)
    ready = {o.entity_id for o in state.options if o.legal and o.targets and not o.subs}
    value = _body(policy, card) + 2 * len(allies) + 2 * sum(e.id in ready for e in allies)
    return value, f"安保机器人给{len(allies)}个其他随从加攻加血，可攻击的随从先拿增益"


def _skull(policy, card, state):
    count = max(0, len(state.group(state.local_id, "HAND")) - 1)
    return (_body(policy, card) + .7 * count + (12 if policy._lethal_threat(state) else 0),
            f"笼中颅骨入场时还有{count}张手牌，按额外生命值和当前嘲讽需求估值")


def _spire(policy, state, size):
    if size <= 0:
        return -12, "没有手牌，保留孤守晶塔的耐久"
    enemies = policy.board(state, 3 - state.local_id)
    # One forced attack with no chosen target. Estimate the weakest net trade,
    # including damage or Poisonous received by our newly summoned demon.
    body = 1.5 + size * 2.2
    trades = []
    for enemy in enemies:
        dealt = policy.incoming_damage(enemy, size)
        if dealt >= enemy.health > 0:
            gain = policy._kill_value(enemy, state)
            if policy.mechanic(enemy, "REBORN") or policy.mechanic(enemy, "DEATHRATTLE"):
                gain *= .6
        else:
            gain = 1.5 if policy.mechanic(enemy, "DIVINE_SHIELD") else min(dealt, enemy.health) * .65
        incoming = enemy.num("ATK")
        loss = body if incoming >= size or incoming > 0 and policy.mechanic(enemy, "POISONOUS") else incoming * .75
        trades.append(gain - loss)
    return body + min(trades, default=0) - 2, f"孤守晶塔召唤{size}/{size}，按可能随机攻击的对象和反伤估值"


def _spire_deployment(policy, card, state):
    if _slots(state) < 2:
        return -8, "地标进场后要再留一个位置，才能召唤恶魔"
    size = len(state.group(state.local_id, "HAND")) - 1
    value, reason = _spire(policy, state, size)
    return 3 + .8 * max(0, value), "部署地标后可用当前手牌启动。" + reason


def location_value(policy, source, state):
    if source.card_id != "JAIL_511" or source.kind != "LOCATION" or not _own_card(policy, source, state, "PLAY"):
        return None
    if not _slots(state):
        return -20, "没有位置召唤孤守晶塔的恶魔，保留耐久"
    return _spire(policy, state, len(state.group(state.local_id, "HAND")))


def _gunners(policy, card, state):
    captain = card.card_id == "CAP_106"
    slots = max(0, _slots(state) - int(captain))
    summons = min(2, slots)
    crew = [e for e in policy.board(state, state.local_id) if not e.num("SILENCED")]
    other_captains = sum(e.card_id == "CAP_106" for e in crew)
    existing = sum(e.card_id == "CAP_107t" for e in crew)
    # Count only extra end-of-turn shots supplied by this play. Random shots
    # are pressure, never certified damage on a particular target.
    shots = summons * (1 + int(captain) + other_captains) + existing * int(captain)
    base = _body(policy, card) if captain else 3
    return base + summons * 2.5 + shots * 1.6, f"按实际空位召唤{summons}个火炮手，回合结束可多开火{shots}次"


_PLAY = {
    "BE_283": _blood_fiend, "CATA_528": _sigil, "FIR_902": _sigil, "BE_208": _beast_buff,
    "JAIL_866": _lethal_recipe, "BE_EVENT_100": _arrival, "BE_EVENT_101": _arrival,
    "DINO_411": _tutor_minion, "CORE_KAR_061": _tutor_minion, "KAR_061": _tutor_minion,
    "EDR_856": _tutor_minion, "BE_014": _spawn_of_cthun,
    "BE_554": _bombardment, "JAIL_312": _wand, "TLC_364": _wand, "TLC_817": _quest, "JAIL_940": _sentence,
    "JAIL_504": _aya, "JAIL_457": _security_bot, "JAIL_511": _spire_deployment,
    "JAIL_513": _skull, "CAP_105": _gunners, "CAP_106": _gunners,
}
_TARGET = {"JAIL_892": _outcast_target, "CAP_804": _haunter_target}
# Slots for the follow-up itself, including its tokens or Colossal appendages.
_ELEMENTAL_SLOTS = {"CORE_UNG_809": 1, "UNG_809t1": 1, "CATA_565": 1, "BE_870": 1,
                    "TLC_482": 3, "CATA_153": 3}


def weak_openers(policy, state, hand):
    weak = set()
    for card in hand:
        if not _own_card(policy, card, state, "HAND"):
            continue
        if card.card_id == "BE_014" and policy.starting_deck is not None and not policy.starting_deck.get("BE_013"):
            weak.add(card.id)
        if card.card_id in ("BE_208", "JAIL_866") and policy.remaining_matching(state, _minion) == 0:
            if card.card_id == "JAIL_866" or not any(e.kind == "MINION" and _tribe(policy, e, "BEAST") for e in hand):
                weak.add(card.id)
        if card.card_id == "DINO_411" and policy.remaining_matching(state, _zero_attack) == 0:
            weak.add(card.id)
    return weak


def play_value(policy, card, state):
    if card.card_id in _AYA_COINS and _own_card(policy, card, state, "HAND", "ROGUE"):
        return _aya_coin(policy, card, state)
    rule = _PLAY.get(card.card_id)
    if rule and _own_card(policy, card, state, "HAND"):
        if card.kind in ("MINION", "LOCATION") and not _slots(state):
            return -100, "没有可用的场上位置"
        return rule(policy, card, state)
    return None


def target_value(policy, source, target, state):
    rule = _TARGET.get(source.card_id)
    if rule and _own_card(policy, source, state, "HAND"):
        return rule(policy, source, target, state)
    return None


def sequence(policy, state, candidates):
    """Order two already legal plays only when both fit this turn."""
    if (state.format_type != "FT_STANDARD" or state.game_type not in ("GT_RANKED", "GT_CASUAL")
            or not state.local_id or policy._lethal_threat(state)):
        return
    owner = policy.hero_class(state, state.local_id)
    if owner not in ("DRUID", "MAGE", "SHAMAN"):
        return
    plays = [a for a in candidates if a.kind == "play" and a.sub_index < 0 and -20 < a.score < 100]
    for action in plays:
        first = state.entity(action.source)
        if not _own_card(policy, first, state, "HAND") or action.score <= 0:
            continue
        if first.card_id not in ("BE_208", "JAIL_312", "CORE_WC_042"):
            continue
        for followup in plays:
            second = state.entity(followup.source)
            if (first.id == second.id or second.controller != state.local_id or second.zone != "HAND"
                    or policy.cost(first) + policy.cost(second) > policy.mana(state)):
                continue
            if first.card_id == "BE_208" and second.kind == "MINION" and _tribe(policy, second, "BEAST"):
                reason = "先给仍在手中的野兽加身材，再出该随从"
            elif first.card_id == "JAIL_312" and second.card_id == "TLC_364" and len(state.group(state.local_id, "HAND")) <= 8:
                reason = "先生成三张奥术飞弹，再一起减费"
            elif (first.card_id == "CORE_WC_042" and second.card_id in _ELEMENTAL_SLOTS
                  and _slots(state) > _ELEMENTAL_SLOTS[second.card_id] and not any(
                      e.card_id == "JAIL_850" and not e.num("SILENCED") for e in policy.board(state, state.local_id))):
                reason = "先下哀嚎蒸汽，再使用元素触发加攻"
            else:
                continue
            if action.score <= followup.score:
                action.score, action.reason = followup.score + 1, reason
