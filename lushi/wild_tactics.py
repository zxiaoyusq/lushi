"""Wild constructed card interactions from the 37.0.3 Legend study."""

from __future__ import annotations

from collections import Counter


DREADSCALE = {"WON_025", "AT_063t"}
ACIDMAW = {"WON_024", "AT_063"}
SYMMETRIC_BURN = {"VAC_419": 4, "WON_062": 3, "GVG_009": 3}
CLASS_CARDS = {
    "DEATHKNIGHT": {"RLK_018"},
    "DEMONHUNTER": {"BT_427"},
    "DRUID": {"TID_001", "VAC_428", "SC_755"},
    "HUNTER": {"WC_007"} | DREADSCALE,
    "MAGE": {"EX1_295", "ETC_206"},
    "PRIEST": set(SYMMETRIC_BURN) | {"DS1_233"},
    "ROGUE": {"SW_405", "TSC_916", "LOOT_412", "TID_078", "TOY_510", "WC_016", "DMF_515"},
    "SHAMAN": {"CFM_696"},
    "WARLOCK": {"LOOT_017", "CS3_002", "CATA_490", "EDR_485", "DINO_402", "ULD_717", "SW_075"},
    "WARRIOR": {"DRG_056"},
}
CARD_HERO = {card_id: hero for hero, ids in CLASS_CARDS.items() for card_id in ids}
NZOTH_ABILITIES = {"BE_017t3", "BE_017t4", "BE_017t5", "BE_017t6"}
PROTOSS = {f"SC_{n}" for n in range(750, 766)} | {"SC_783"}


def _applies(policy, entity, state):
    expected = CARD_HERO.get(entity.card_id)
    return (expected is not None and state.format_type == "FT_WILD"
            and state.game_type in ("GT_RANKED", "GT_CASUAL")
            and entity.zone == "HAND" and entity.controller == state.local_id and not entity.num("SILENCED")
            and not entity.num("ASSEMBLED_MINION") and policy.hero_class(state, state.local_id) == expected)


def _slots(state):
    return max(0, 7 - sum(entity.kind in ("MINION", "LOCATION") for entity in state.group(state.local_id, "PLAY")))


def _tribe(policy, entity, race):
    card = policy.card(entity)
    return bool({race, "ALL"} & ({card.get("race")} | set(card.get("races", ()))))


def _body(policy, entity):
    return 5 + policy.minion_value(entity) * .75


def _poison_wave(policy, state):
    enemies = policy.board(state, 3 - state.local_id)
    return [entity for entity in enemies if entity.health > policy.incoming_damage(entity, 1) > 0
            and not entity.num("CANT_BE_DESTROYED")]


def _confirmed_deaths(state):
    # Direct destruction leaves no damage. Live zone transitions also count
    # an entity resurrected and killed again. A partial old log can still
    # prove a death via lethal damage. The same death may have both records.
    lethal_graves = Counter(unit.card_id for unit in state.group(state.local_id, "GRAVEYARD", "MINION")
                            if unit.card_id and 0 < unit.num("HEALTH") <= unit.num("DAMAGE"))
    return lethal_graves | Counter(state.dead_minion_ids.get(state.local_id, {}))


def _discarded_minions(state):
    # The Occultist's only targeted effect on an allied card is its discard.
    # A minion in GRAVEYARD alone might instead have died or burned.
    discarded = []
    units = state.group(state.local_id, "GRAVEYARD", "MINION") + state.group(state.local_id, "PLAY", "MINION")
    for unit in units:
        # A summon actually produced by Dinomancer is positive evidence even
        # if the log began after the original discard.
        creator = state.entities.get(unit.num("CREATOR") or unit.num("DISPLAYED_CREATOR"))
        if creator and creator.card_id == "UNG_830" and creator.controller == state.local_id:
            discarded.append(unit)
            continue
        cause = state.entities.get(unit.num("LAST_AFFECTED_BY"))
        if (unit.zone == "GRAVEYARD" and cause and cause.card_id == "CATA_490" and cause.controller == state.local_id
                and not unit.num("NUM_TURNS_IN_PLAY") and unit.num("DAMAGE") == 0):
            discarded.append(unit)
    return discarded


def _cheap_rattle(card):
    return card.get("cost", 99) <= 4 and "DEATHRATTLE" in card.get("mechanics", ())


def _illusionist_target(card):
    return (card.get("type") == "MINION" and card.get("id") != "RLK_217"
            and "DEATHRATTLE" in card.get("mechanics", ()))


def _reveler_target(card):
    return card.get("type") == "MINION" and card.get("id") != "REV_015"


def _expensive_minion(card):
    return card.get("type") == "MINION" and card.get("cost", 0) >= 7


def _available(policy, state, card_id):
    """Public cards we can still use plus possible copies in the library."""
    if any(e.card_id == card_id and e.controller == state.local_id and e.zone in ("HAND", "PLAY")
           and not e.num("SILENCED")
           for e in state.entities.values()):
        return True
    count = policy.remaining_copies(state, (card_id,))
    return None if count is None else count > 0


def _boar_progress_value(policy, state):
    deaths = _confirmed_deaths(state)
    progress = deaths["SW_075"]
    if progress >= 9:
        return _sword_value(policy, state)
    remaining = policy.remaining_copies(state, ("SW_075",))
    live = sum(e.card_id == "SW_075" and e.controller == state.local_id and e.zone in ("HAND", "PLAY")
               for e in state.entities.values())
    if remaining is not None and progress + live + remaining >= 10:
        return 13
    masks = _available(policy, state, "DINO_402")
    if masks is True:
        another = any(e.card_id == "SW_075" for e in state.group(state.local_id, "HAND"))
        on_board = sum(e.card_id == "SW_075" for e in policy.board(state, state.local_id))
        if not another and on_board == 1 and (remaining == 0 or any(
                e.card_id == "DINO_402" for e in state.group(state.local_id, "HAND"))):
            return -10  # Preserve the only available Mask target.
        return 9
    # The Boarlock loop needs the sheep AND Dinomancer AND a renewable
    # N'Zoth. A lost Boar alone cannot pay towards ten real deaths.
    god = True if any(e.card_id == "BE_017" for e in _discarded_minions(state)) else _available(policy, state, "BE_017")
    sheep = True if deaths["GVG_076"] else _available(policy, state, "GVG_076")
    dino = True if deaths["UNG_830"] else _available(policy, state, "UNG_830")
    if all(x is True for x in (god, sheep, dino)):
        return 12
    if not any(x is False for x in (god, sheep, dino)):
        return 7
    # A variant can use a different copying or resurrection engine. Give a
    # small setup bonus without promising a complete alternate loop.
    if any(_available(policy, state, cid) is True for cid in ("LOOT_161", "SCH_514", "OG_133")):
        return 4
    return 0


def _sketchy(policy, state):
    count = policy.remaining_matching(state, _cheap_rattle)
    if count == 0:
        return -14, "没有四费及以下的亡语牌可抽，保留简略情报"
    if count is None:
        visible = [e for e in state.group(state.local_id, "DECK") if e.card_id and
                   policy.cost(e) <= 4 and policy.mechanic(e, "DEATHRATTLE")]
        if not visible:
            return -4, "牌库资料不完整，尚未看到可抽取的低费亡语"
        if len(state.group(state.local_id, "HAND")) >= 10 and all(e.card_id == "RLK_217" for e in visible):
            return -8, "已看到幻术师，先给它可能生成的复制留出空间"
        return 2 + policy._draw_value(state, 1, targeted=True), "牌库里可见低费亡语，根据已知目标估值"
    solo = policy.remaining_matching(state, lambda c: _cheap_rattle(c) and c.get("id") != "RLK_217") == 0
    has_illusionist = policy.remaining_matching(state, lambda c: _cheap_rattle(c) and c.get("id") == "RLK_217")
    hand_size = len(state.group(state.local_id, "HAND"))
    draw = policy._draw_value(state, 1, targeted=True)
    if solo and has_illusionist:
        copies = policy.remaining_matching(state, _illusionist_target)
        if hand_size >= 10:
            if copies != 0:
                return -8, "满手时简略情报抽入幻术师后没有位置收下亡语复制"
            return -3, "满手且幻术师没有复制目标，四费只能把幻术师换进手里"
        return draw + (6 if copies else 1), "抽入天灾幻术师，按牌库中其他亡语随从判断复制收益"
    return draw + (1 if count is None else 2), "定向抽取一张低费亡语牌，按实际牌池估值"


def _pylons(policy, card, state):
    mana = policy.mana(state) - policy.cost(card)
    payoffs = [e for e in state.group(state.local_id, "HAND") if e.id != card.id and
               (e.card_id in PROTOSS or e.num("PROTOSS")) and 0 < policy.cost(e) <= mana + 2
               and (e.kind != "MINION" or _slots(state))]
    discount = max((min(2, policy.cost(e)) for e in payoffs), default=0)
    engines = sum(e.card_id in ("JAIL_718", "EX1_095", "CORE_EX1_095") and not e.num("SILENCED")
                  for e in policy.board(state, state.local_id))
    draw = 0
    if engines:
        remaining = policy.remaining_matching(state, lambda c: True)
        drawn = min(engines, remaining) if remaining is not None else engines
        draw = policy._draw_value(state, drawn, targeted=True)
        if drawn < engines:
            player = state.entities.get(state.players.get(state.local_id))
            hero = policy.hero(state, state.local_id)
            fatigue = player.num("FATIGUE") if player else 0
            if hero and not policy.mechanic(hero, "IMMUNE"):
                first = 2 if policy.mechanic(hero, "DIVINE_SHIELD") else 1
                damage = sum(fatigue + n for n in range(first, engines - drawn + 1)) * policy.damage_multiplier(hero)
                if damage >= policy.effective_health(hero):
                    return -1000, "拍卖师触发的疲劳会使己方英雄死亡"
                draw -= damage * 2
    if not discount and draw <= 0:
        return -12, "本回合没有能接上的星灵牌或有效过牌，保留建造水晶塔"
    return discount * 3 + draw, "按手里可接的星灵牌和场上拍卖师的实际抽牌估值"


def _kobold_pulls(policy, state, excluded, summons):
    pool = [e for e in state.group(state.local_id, "HAND") if e.id not in excluded and
            (e.kind == "MINION" or not e.card_id and not e.kind)]
    if not pool or summons <= 0:
        return 0, 0
    values = []
    for card in pool:
        if not card.card_id:
            values.append(0)
        elif card.card_id == "BE_017":
            values.append(20 if policy.cost(card) > policy.mana(state) else 6)
        elif card.card_id == "RLK_217" and policy.remaining_matching(state, _illusionist_target):
            values.append(6)
        elif policy.mechanic(card, "DEATHRATTLE"):
            values.append(2)
        else:
            # The original hand card becomes a 1/1 and skips its Battlecry.
            values.append(1 - max(0, policy.cost(card) - 1) - 3 * policy.mechanic(card, "BATTLECRY"))
    count = min(summons, len(pool))
    return count * sum(values) / len(pool), count


def _shatter_armed(state, card):
    hero = next(iter(state.group(state.local_id, "PLAY", "HERO")), None)
    owners = {eid for eid in (state.players.get(state.local_id), hero.id if hero else None) if eid}
    return any(e.zone == "PLAY" and e.kind == "ENCHANTMENT" and (
        e.card_id == "TID_078e" and e.num("ATTACHED") in owners or
        e.card_id == "TID_078e2" and e.num("ATTACHED") == card.id) for e in state.entities.values())


def _hand_illusionist(policy, card, state):
    hand = state.group(state.local_id, "HAND")
    if card.card_id == "TID_078":
        kobold = next((e for e in hand if e.card_id == "LOOT_412"), None)
        if not kobold or _slots(state) < 2 or _shatter_armed(state, kobold):
            return _body(policy, card), "按碎冰蹒跚者本体估值，等待实际的亡语衔接"
        combo_cost = policy.cost(card) + max(0, policy.cost(kobold) - 1)
        reward, _ = _kobold_pulls(policy, state, {card.id, kobold.id}, 1)
        if reward <= 0:
            return _body(policy, card) - 4, "手中没有值得立即从手牌拉出的随从，保留亡语本体"
        return (_body(policy, card) + reward * (1.1 if combo_cost <= policy.mana(state) else .3),
                "先下碎冰蹒跚者移出随机池，让狗头人幻术师减费并在使用后触发亡语")
    reward, count = _kobold_pulls(policy, state, {card.id}, 1)
    if _shatter_armed(state, card):
        return reward if count and reward > 0 else -15, "碎冰效果会让幻术师立即死亡，按此时手牌中的随从估值"
    if reward <= 0 and _available(policy, state, "BE_017") is True and not policy._lethal_threat(state):
        return -4, "恩佐斯仍可到手，先保留狗头人幻术师，避免亡语拉空或削弱其他手牌"
    return _body(policy, card) + reward * .5, "保留幻术师的站场价值，亡语按随机手牌随从成为1/1后的收益估值"


def _rogue_draw(policy, card, state):
    combo = False
    if card.card_id == "DMF_515":
        player = state.entities.get(state.players.get(state.local_id))
        combo = bool(player and player.num("NUM_CARDS_PLAYED_THIS_TURN") > 0)
    minions = policy.remaining_matching(state, lambda c: c.get("type") == "MINION")
    n = min(2 if card.card_id == "WC_016" else 1, 1 if minions is None else minions)
    if card.card_id == "DMF_515":
        spells = policy.remaining_matching(state, lambda c: c.get("type") == "SPELL")
        n = int(spells != 0) + (n if combo else 0)
    if not n:
        return -14, "定向抽牌没有当前可命中的牌，保留这张过牌"
    draw = policy._draw_value(state, n, targeted=True)
    if card.card_id == "TOY_510":
        pirates = policy.remaining_matching(state, lambda c: c.get("type") == "MINION" and
            bool({"ALL", "PIRATE"}.intersection(c.get("races", ())) or c.get("race") in ("ALL", "PIRATE")))
        if minions and pirates and len(state.group(state.local_id, "HAND")) < 10:
            draw += 2 * min(1, pirates / minions)
    return draw, f"按当前牌库及连击状态至多抽{n}张，额外收益取决于实际抽到的牌"


def _mask_target(policy, source, target, state):
    if (target.zone != "PLAY" or target.kind != "MINION" or target.controller != state.local_id
            or policy.dormant(target) or policy.card(target).get("rarity") == "LEGENDARY" or target.num("ELITE")):
        return -100, "蝙蝠面具需要场上非传说的友方随从"
    copies = _slots(state)
    if not copies:
        return -16, "没有空位放入蝙蝠面具的复制"
    loss = max(0, target.num("ATK") - 1) * 1.4 + max(0, target.health - 1) * .7
    if target.card_id == "SW_075" and not target.num("SILENCED"):
        dead = _confirmed_deaths(state)["SW_075"]
        live = sum(e.card_id == "SW_075" for e in policy.board(state, state.local_id))
        needed = max(0, 10 - dead - live)
        bonus = 11 if dead < 10 <= dead + live + copies else 0
        return copies * 3 + min(needed, copies) * 2 + bonus - loss, f"用{copies}个空位复制野猪，已有{dead}只死亡，等实际死亡再计算符文剑"
    independent = 1.5 + 2 * policy.mechanic(target, "DEATHRATTLE") + 2 * policy.mechanic(target, "TAUNT")
    reserve = 7 if not policy._lethal_threat(state) and any(
        e.card_id == "SW_075" for e in state.group(state.local_id, "HAND")) else 0
    return independent * copies - loss - 4 - reserve, f"按原身材的损失、手中野猪和{copies}个1/1复制的实际能力估值"


def weak_openers(policy, state, hand):
    weak = set()
    for card in hand:
        if not _applies(policy, card, state):
            continue
        if card.card_id == "SW_405" and policy.remaining_matching(state, _cheap_rattle) == 0:
            weak.add(card.id)
        if card.card_id in ("WC_016", "TOY_510") and policy.remaining_matching(state, lambda c: c.get("type") == "MINION") == 0:
            weak.add(card.id)
        if card.card_id == "EDR_485" and policy.remaining_matching(state, _expensive_minion) == 0:
            weak.add(card.id)
        if card.card_id == "SW_075" and _boar_progress_value(policy, state) == 0:
            weak.add(card.id)
        if card.card_id == "SC_755":
            payoff = any(e.id != card.id and (e.card_id in PROTOSS or e.num("PROTOSS")) and policy.cost(e) > 0 for e in hand)
            stock = policy.remaining_matching(state, lambda c: c.get("id") in PROTOSS and c.get("cost", 0) > 0
                                              or c.get("id") in ("JAIL_718", "EX1_095", "CORE_EX1_095"))
            if not payoff and stock == 0 and not any(e.card_id in ("JAIL_718", "EX1_095", "CORE_EX1_095") for e in hand):
                weak.add(card.id)
    return weak


def _sword_value(policy, state):
    weapon = policy.weapon(state, state.local_id)
    if weapon and weapon.card_id == "SW_075t":
        remaining = weapon.num("DURABILITY", weapon.num("HEALTH")) - weapon.num("DAMAGE")
        return max(0, 3 - remaining) * 8 - 3
    return 50


def _simple_face_hit(policy, state, hero):
    if (hero.num("CANT_BE_DAMAGED") or hero.num("CANT_BE_REDUCED_BELOW_1")
            or state.group(hero.controller, "SECRET") or policy.weapon(state, hero.controller)):
        return False
    attachments = {hero.id, state.players.get(hero.controller)}
    if any(unit.kind == "ENCHANTMENT" and unit.zone in ("PLAY", "SETASIDE") and unit.num("ATTACHED") in attachments
           for unit in state.entities.values()):
        return False
    bodies = policy.board(state, state.local_id) + policy.board(state, 3 - state.local_id)
    return all(unit.card_id == "SW_446" or unit.num("SILENCED") or not policy.text(unit) for unit in bodies)


def _hero_hits(policy, entity, state):
    """Symmetric burn must survive its own hit, including both players' Attendants."""
    own, enemy = policy.hero(state, state.local_id), policy.hero(state, 3 - state.local_id)
    if not own or not enemy:
        return -20, "等待双方英雄状态"
    board = policy.board(state, state.local_id) + policy.board(state, 3 - state.local_id)
    attendants = sum(unit.card_id == "SW_446" and not unit.num("SILENCED") for unit in board)
    amount = SYMMETRIC_BURN.get(entity.card_id, 5) + attendants
    if entity.kind == "SPELL":
        amount += policy.spell_power(state)
    self_hit = policy.incoming_damage(own, amount) if entity.card_id in SYMMETRIC_BURN else 0
    paid = policy.cost(entity) if entity.num("HEALTH_COST_INSTEAD") or entity.num("COSTS_HEALTH") else 0
    if self_hit + paid >= policy.effective_health(own):
        return -1000, "双向直伤会耗尽己方有效生命，保留这张牌"
    dealt = policy.incoming_damage(enemy, amount)
    value = _body(policy, entity) if entity.kind == "MINION" else 0
    # Other triggers, weapons and secrets can alter resolution. Never certify
    # lethal from a generated random ping or an unknown board interaction.
    if dealt >= policy.effective_health(enemy) > 0 and _simple_face_hit(policy, state, enemy):
        return 1500, f"计入虚触侍从和护甲，己方能承受{self_hit}点反伤，直接造成{dealt}点终结伤害"
    value += dealt * policy._face_pressure() - self_hit * (2.5 if policy._lethal_threat(state) else .65)
    return value - 2, f"双方虚触侍从共{attendants}个，预计敌方受伤{dealt}、己方受伤{self_hit}"


def face_attack_replaced(policy, source, target):
    return (source.card_id == "JAIL_443" and source.kind == "MINION"
            and not source.num("SILENCED") and not source.num("ASSEMBLED_MINION")
            and target.kind == "HERO" and target.controller != source.controller)


def attack_value(policy, source, target, state):
    if (source.card_id == "SW_075" and not source.num("SILENCED") and target.kind == "MINION"
            and target.controller != source.controller and policy.hero_class(state, state.local_id) == "WARLOCK"
            and not policy.mechanic(source, "IMMUNE_WHILE_ATTACKING")
            and policy.incoming_damage(source, target.num("ATK")) > 0
            and (policy.incoming_damage(source, target.num("ATK")) >= source.health
                 or policy.mechanic(target, "POISONOUS"))):
        prize = _boar_progress_value(policy, state)
        if not prize:
            return None  # The normal attack scorer still values damage and trades.
        dealt = policy.incoming_damage(target, source.num("ATK"))
        trade = policy._kill_value(target, state) if dealt >= target.health else min(dealt, target.health)
        if prize < 0:
            return trade + prize, "按面具可复制的本体、符文剑耐久和交换收益评估是否值得牺牲"
        return prize + trade, "野猪可通过交换死亡，保留献祭法术，结算后按实际死亡进度重算"
    if not face_attack_replaced(policy, source, target):
        return None
    if policy.mechanic(target, "IMMUNE") or policy.mechanic(target, "DIVINE_SHIELD"):
        return 0, "英雄有保护，保留活体疫病的交换机会"
    setup = min(8, source.num("ATK")) * (.25 if policy._lethal_threat(state) else .9)
    return setup, "活体疫病攻击英雄会把疾疫洗入其牌库，当前英雄生命值不减少"


def play_value(policy, entity, state):
    if not _applies(policy, entity, state):
        return None
    card_id, me = entity.card_id, state.local_id
    hand = state.group(me, "HAND")
    player = state.entities.get(state.players.get(me))
    if entity.kind == "MINION" and not _slots(state):
        return -100, "没有随从空位"
    if card_id in SYMMETRIC_BURN or card_id == "DS1_233":
        return _hero_hits(policy, entity, state)
    if card_id == "SC_755":
        return _pylons(policy, entity, state)
    if card_id == "SW_075":
        masks = [e for e in hand if e.card_id == "DINO_402"]
        boars = [e for e in policy.board(state, me) if e.card_id == card_id and not e.num("SILENCED")]
        if masks and not boars:
            if _slots(state) >= 2 and any(policy.cost(entity) + policy.cost(e) <= policy.mana(state) for e in masks):
                return _body(policy, entity) + 11, "先下野猪，为本回合的蝙蝠面具准备复制目标"
            if sum(e.card_id == card_id for e in hand) == 1 and not policy._lethal_threat(state):
                return -4, "手中只有这只野猪，等能同回合复制时再部署"
        return _body(policy, entity), "按野猪本体和当前场面部署，实际死亡结算后再推进进度"
    if card_id in ("LOOT_412", "TID_078"):
        return _hand_illusionist(policy, entity, state)
    if card_id in ("WC_016", "TOY_510", "DMF_515"):
        return _rogue_draw(policy, entity, state)
    if card_id == "ULD_717":
        allies = [e for e in policy.board(state, me) if not e.num("CANT_BE_DESTROYED")]
        boars = [e for e in allies if e.card_id == "SW_075" and not e.num("SILENCED")]
        if not boars:
            return None
        enemies = sorted(policy._kill_value(e, state) if not e.num("CANT_BE_DESTROYED") else 0
                         for e in policy.board(state, 3 - me))
        gain = sum(enemies[:len(allies)]) - sum(policy.minion_value(e) for e in allies)
        progress = _confirmed_deaths(state)["SW_075"]
        if progress + len(boars) >= 10:
            gain += max(0, _sword_value(policy, state))
        else:
            gain += len(boars) * _boar_progress_value(policy, state)
        return gain, f"火焰之灾祸可牺牲{len(boars)}只野猪，计入双方场面和此前已确认的死亡"
    if card_id == "BT_427":
        died = player.num("NUM_FRIENDLY_MINIONS_THAT_DIED_THIS_TURN") if player else 0
        if died <= 0:
            return -14, "本回合尚无已确认的友方死亡，先交换再用灵魂盛宴"
        deck_size = len(state.group(me, "DECK"))
        hero = policy.hero(state, me)
        if hero and player and (deck_size or state.group(me, "GRAVEYARD")) and died > deck_size:
            missed = died - deck_size
            first = 2 if policy.mechanic(hero, "DIVINE_SHIELD") else 1
            fatigue = sum(player.num("FATIGUE") + i for i in range(first, missed + 1))
            if not policy.mechanic(hero, "IMMUNE") and fatigue * policy.damage_multiplier(hero) >= policy.effective_health(hero):
                return -1000, "灵魂盛宴的额外抽牌会造成致死疲劳"
        return policy._draw_value(state, died), f"灵魂盛宴按本回合已死亡的{died}个友方随从和手牌空位过牌"
    if card_id in DREADSCALE:
        body = _body(policy, entity)
        has_acidmaw = any(unit.card_id in ACIDMAW and not unit.num("SILENCED") for unit in policy.board(state, me))
        bloom = any(card.card_id == "WC_007" and policy.cost(card) + policy.cost(entity) <= policy.mana(state) for card in hand)
        if has_acidmaw or bloom:
            victims = _poison_wave(policy, state)
            return body + sum(policy.minion_value(unit) * .7 for unit in victims), f"恐鳞回合末的伤害可配合剧毒或酸喉，现有{len(victims)}个高血目标"
        return None
    if card_id == "EX1_295":
        secrets = state.group(me, "SECRET")
        if len(secrets) >= 5 or any(x.card_id == card_id for x in secrets):
            return -30, "已有寒冰屏障或奥秘区已满"
        return (43 if policy._lethal_threat(state) else 8), "寒冰屏障为宇宙法争取下个回合，优先挡住可见的致死压力"
    if card_id == "ETC_206":
        finale = policy.cost(entity) == policy.mana(state)
        # Casting frees one slot, then Discover fills it. Finale still needs
        # room at end of turn to recover the original card.
        if finale and len(hand) < 10:
            return 13, "压轴施放巅峰无限，发现减费法术并留出回手空位"
        return (1 if len(hand) >= 9 else 5), "先花其他费用，争取巅峰无限压轴回手"
    if card_id == "SW_405":
        return _sketchy(policy, state)
    if card_id == "TSC_916":
        combo = bool(player and player.num("NUM_CARDS_PLAYED_THIS_TURN") > 0)
        return (3 + policy._draw_value(state, 1) if combo else 1), ("连击已生效，探底后抽牌" if combo else "先触发连击再用垂钓时光，当前只能探底")
    if card_id == "CFM_696":
        targets = [unit for unit in policy.board(state, 3 - me) if policy.card(unit).get("cost", 0) > 0
                   and not unit.num("CANT_TRANSFORM")]
        engine = sum(policy.mechanic(unit, "DEATHRATTLE") or policy.mechanic(unit, "REBORN") for unit in targets)
        buffs = sum(max(0, unit.num("ATK") - policy.card(unit).get("attack", unit.num("ATK"))) for unit in targets)
        return engine * 10 + min(buffs, 12) + min(4, len(targets)) - 5, f"衰变可拆掉{engine}个亡语或复生组件和已知攻击增益，变形后的身材随机"
    if card_id == "DRG_056":
        # A second Brigand alone is not a cheaper enabler. Prefer genuinely
        # playable alternatives; a dormant body/location still occupies a slot.
        others = {o.entity_id for o in state.options if o.legal and not o.subs}
        pirate = any(card.id != entity.id and card.card_id != card_id and card.kind == "MINION"
                     and card.id in others and policy.cost(card) <= policy.mana(state) and _tribe(policy, card, "PIRATE") for card in hand)
        if pirate and _slots(state) >= 2:
            return -15, "先用另一张海盗，给空降歹徒留一个空位从手牌免费入场"
        return None
    if card_id == "CATA_490":
        return _body(policy, entity), "魔眼秘术师的站场价值另加所选弃牌收益"
    if card_id == "EDR_485":
        remaining = policy.remaining_matching(state, _expensive_minion)
        return _body(policy, entity) + (3 if remaining else 0), "腐心树妖按本体和牌库中七费及以上随从的实际余量估值"
    # These spells depend on a target. Keep a targetless/incomplete option
    # below the play threshold even after generic mana-fill bonuses.
    return -3, "按当前合法目标评估效果"


def target_value(policy, source, target, state):
    if not _applies(policy, source, state):
        return None
    card_id, me = source.card_id, state.local_id
    if card_id == "DINO_402":
        return _mask_target(policy, source, target, state)
    if card_id == "CATA_490":
        if target.zone != "HAND" or target.controller != me or target.id == source.id:
            return -100, "弃牌目标必须是另一张己方手牌"
        draws = {"WW_441": 2, "BT_300": 3}.get(target.card_id)
        if draws:
            return 2 + policy._draw_value(state, draws, freed=2), f"弃掉{target.name}补{draws}张，计入实际手牌空间"
        if target.card_id == "BE_017" and _available(policy, state, "UNG_830") is True:
            other_discards = any(unit.card_id != "BE_017" for unit in _discarded_minions(state))
            return (2 if other_discards else 5), "仍有恐龙统领可用，弃恩佐斯能将它放入统领的随机召唤池"
        return -6 - policy.cost(target) * .6 - 5 * policy.is_deck_core(target.card_id), "弃牌按当前价值和实际构筑的核心组件估值"
    if card_id not in {"RLK_018", "TID_001", "VAC_428", "WC_007", "LOOT_017", "CS3_002"}:
        return None
    enemy = target.controller == 3 - me
    if target.zone != "PLAY" or policy.dormant(target):
        return -100, "目标需要已经在场且醒着"
    if card_id == "TID_001":
        if not enemy or target.kind not in ("MINION", "HERO") or policy.mechanic(target, "IMMUNE"):
            return -100, "月光射线需要可造成伤害的敌人"
        per_hit = (1 + policy.spell_power(state)) * policy.damage_multiplier(target)
        total = per_hit * (2 - int(policy.mechanic(target, "DIVINE_SHIELD")))
        if target.kind == "HERO":
            health = policy.effective_health(target)
            # Two distinct pings can trigger separate reactions. Keep this
            # below lethal overrides whenever there are unresolved reactions.
            if 0 < health <= total and _simple_face_hit(policy, state, target):
                return 1500, f"月光射线分两次结算，计入法强和圣盾后可造成{total}点伤害"
            return total * (2 if health <= 10 else .6), "按两段法伤压低生命，保留未触发的回响收益"
        return (policy._kill_value(target, state) + 3 if 0 < target.health <= total else total * .8 + 2), f"逐段计算月光射线，圣盾只挡第一段，最多造成{total}点伤害"
    if target.kind != "MINION":
        return -100, "需要场上随从"
    if card_id == "RLK_018":
        damage = policy.incoming_damage(target, 3 + policy.spell_power(state))
        if not enemy or policy.mechanic(target, "IMMUNE"):
            return -100, "凋零打击优先处理有效的敌方随从"
        if damage >= target.health > 0 and not target.num("CANT_BE_DESTROYED"):
            return 3 + policy._kill_value(target, state) + (7 if _slots(state) else 0), "凋零打击击杀后按空位估值突袭僵尸"
        return 3 if policy.mechanic(target, "DIVINE_SHIELD") else 2 + min(damage, target.health) * .65, "这次只削血或破盾，暂不计入突袭僵尸"
    if card_id == "VAC_428":
        if enemy:
            if target.num("FROZEN") or target.num("CANT_BE_FROZEN") or policy.mechanic(target, "IMMUNE"):
                return -10, "目标已冻结或无法被新冻结"
            return target.num("ATK") * (2 if policy._lethal_threat(state) else .8), "冻结敌方场攻，争取发动回合"
        reserve = policy.mana(state) - policy.cost(source)
        gains = {0: 0}
        for card in state.group(me, "HAND"):
            if card.card_id not in ("TID_001", "CS2_008", "SC_753", "CORE_AT_037", "AT_037"):
                continue
            cost = policy.cost(card)
            hits = 2 if card.card_id == "TID_001" else 1
            for spent, damage in list(gains.items()):
                if spent + cost <= reserve:
                    gains[spent + cost] = max(gains.get(spent + cost, 0), damage + hits)
        burst = max(gains.values())
        if not burst:
            return -5, "手中没有本回合可衔接的伤害法术，保留顺水漂流的冻结或法强"
        return 2 + min(burst, 4) * 3 + min(3, target.health * .35), "给友方随从法强，按剩余费用可衔接的实际伤害段数估值"
    if card_id == "WC_007":
        if enemy or not _tribe(policy, target, "BEAST") or policy.mechanic(target, "POISONOUS"):
            return -100, "毒蛇花需要一只尚无剧毒的友方野兽"
        if target.card_id in DREADSCALE and not target.num("SILENCED"):
            victims = _poison_wave(policy, state)
            if victims:
                return 4 + sum(policy.minion_value(v) for v in victims), f"让恐鳞回合末的群伤获得剧毒，目前可处理{len(victims)}个高血随从"
        ready = any(o.entity_id == target.id and o.legal and
                    any((v := state.entities.get(t)) and v.controller != me and v.kind == "MINION"
                        and v.health > policy.incoming_damage(v, target.num("ATK")) > 0 for t in o.targets) for o in state.options)
        return (9 if ready else -5), "普通野兽按本回合是否有可用的剧毒交换估值"
    if enemy or target.num("CANT_BE_DESTROYED"):
        return -100, "献祭必须选择己方可消灭的随从"
    if card_id == "LOOT_017" and policy._healing_reversed(state):
        return -1000, "本方治疗转伤期间保留黑暗契约"
    hero = policy.hero(state, me)
    heal = min(8, hero.num("DAMAGE")) if card_id == "LOOT_017" and hero else 0
    value = 2 + heal * (2 if policy._lethal_threat(state) else .85) - policy.minion_value(target)
    if card_id == "CS3_002" and len(policy.board(state, me)) >= 6:
        value += 8
    if target.card_id == "SW_075" and not target.num("SILENCED"):
        prize = _boar_progress_value(policy, state)
        if prize < 0:
            return value + prize, "按现有符文剑耐久和面具复制目标保留野猪"
        if prize > 0:
            return value + prize, "按已死的野猪和实际可用组件推进十只死亡条件，符文剑等待亡语结算"
    return value, "比较献祭损失、实际治疗和可获得的站场"


def nzoth_ability_value(policy, ability, target, state):
    """Called only for a legal BE_017 sub-option. Targets are its server-offered entities."""
    card_id, me = ability.card_id, state.local_id
    if card_id not in NZOTH_ABILITIES:
        return None
    if card_id in ("BE_017t3", "BE_017t5"):
        if target is not None or not _slots(state):
            return -100, "召唤能力需要己方空位"
        if card_id == "BE_017t3":
            return 12, "发现并召唤一个五费及以上的亡语随从，待实际发现选项再决定"
        dead = {cid for cid in _confirmed_deaths(state) if "DEATHRATTLE" in policy.cards.get(cid).get("mechanics", ())}
        count = min(4, len(dead), _slots(state))
        return 9 * count - 3, f"按已辨认的不同亡语死者和场位，可复活{count}种"
    if target is None or target.kind != "MINION" or target.zone != "PLAY" or target.controller != me or policy.dormant(target):
        return -100, "该能力需要另一个合法友方随从"
    if card_id == "BE_017t6":
        enemies = policy.board(state, 3 - me)
        value = sum(min(2, policy.incoming_damage(unit, 2), max(0, unit.health)) for unit in enemies)
        return min(10, value) + (2 if enemies and target.health <= 2 else 0), "给予之后能触发的敌方群伤亡语，当前不计入已清场"
    if not policy.mechanic(target, "DEATHRATTLE") or target.num("SILENCED"):
        return -30, "该随从当前没有可重复触发的亡语"
    if target.card_id == "SW_075":
        if _confirmed_deaths(state)["SW_075"] >= 10:
            return _sword_value(policy, state), "已核对十只野猪死亡，重复亡语可以装备符文剑，按现有武器耐久估值"
        return -8, "重复野猪亡语不会增加死亡次数，当前死亡进度不足十只"
    if target.card_id == "RLK_217":
        free = max(0, 10 - len(state.group(me, "HAND")))
        pool = policy.remaining_matching(state, _illusionist_target)
        if pool == 0:
            return -8, "牌库中没有其他亡语随从可供幻术师复制"
        return min(2, free) * (3 if pool is None else 7) - 1, "两次亡语均可复制同一张牌库随从，按实际手牌空位估值"
    if target.card_id == "LOOT_412":
        value, count = _kobold_pulls(policy, state, set(), min(2, _slots(state)))
        return value - 1, f"两次狗头人幻术师亡语最多从手牌拉出{count}个实际随从，会消耗这些手牌"
    if target.card_id == "REV_015":
        pool = policy.remaining_matching(state, _reveler_target)
        if pool == 0:
            return -8, "牌库中没有其他随从可供假面狂欢者复制"
        return min(2, _slots(state)) * (2 if pool is None else 6) - 1, "按场位估算两次召唤，复制会保留牌库中的原随从"
    if target.card_id == "EDR_485":
        pool = policy.remaining_matching(state, _expensive_minion)
        count = min(2, 1 if pool is None else pool)
        return policy._draw_value(state, count, freed=0, targeted=True) - 1, f"重复腐心树妖亡语至多抽{count}张七费及以上随从"
    if target.card_id == "UNG_830":
        if not _discarded_minions(state):
            return -2, "尚未辨认出已弃掉的随从，保留恐龙统领的重复亡语"
        return min(2, _slots(state)) * 6 - 1, "有已弃随从可供恐龙统领反复召唤，按空位估值"
    if target.card_id == "GVG_076":
        # First-wave deaths can remove the sheep or change the remaining
        # board. Count the visible first pulse on both sides, not a free wipe.
        enemy_hits = sum(min(policy.incoming_damage(unit, 2), max(0, unit.health)) for unit in policy.board(state, 3 - me))
        own_board = policy.board(state, me)
        own_hits = sum(min(policy.incoming_damage(unit, 2), max(0, unit.health)) for unit in own_board)
        dying = [unit for unit in own_board if policy.incoming_damage(unit, 2) >= unit.health > 0
                 and not unit.num("SILENCED") and not unit.num("CANT_BE_DESTROYED")]
        boars = sum(unit.card_id == "SW_075" for unit in dying)
        setup = 0
        if boars and policy.hero_class(state, me) == "WARLOCK":
            progress = _confirmed_deaths(state)["SW_075"]
            setup = _sword_value(policy, state) if progress + boars >= 10 else boars * _boar_progress_value(policy, state)
            # The confirmed first pulse kills the sheep. Its own Deathrattle
            # and the second trigger can then kill a Dinomancer and re-summon
            # a discarded N'Zoth. Random pools and later damage stay conditional.
            if target in dying and any(e.card_id == "BE_017" for e in _discarded_minions(state)) and any(
                    e.card_id == "UNG_830" and not e.num("SILENCED") and
                    policy.incoming_damage(e, 2) > 0 and e.health <= 3 * policy.incoming_damage(e, 2) for e in own_board):
                setup += 12
        return enemy_hits - own_hits + setup, "引爆绵羊按第一波的双方受伤、野猪死亡和已验证的弃牌召唤机会估值"
    return 2, "可触发其亡语两次，按未知结果保守估值"
