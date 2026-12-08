import json
import io

import pytest

from lushi.cards import Cards, decode_deck, plain_text
from lushi.policy import Action, Policy
from lushi.state import Choice, Entity, GameState, Option


DATA = [
    {"id": "HERO_10bp", "name": "恶魔之爪", "type": "HERO_POWER", "cost": 1,
     "text": "在本回合中+$a1攻击力。"},
    {"id": "TIME_449", "name": "绵延传承", "type": "SPELL", "cost": 3,
     "text": "在本回合中，使你的英雄获得+4攻击力。"},
    {"id": "TIME_444", "name": "迷时战刃", "type": "WEAPON", "cost": 1, "attack": 2, "health": 2,
     "mechanics": ["DEATHRATTLE"]},
    {"id": "TIME_020t1", "name": "塞纳留斯之斧", "type": "WEAPON", "cost": 3, "attack": 3, "health": 2,
     "mechanics": ["LIFESTEAL"]},
    {"id": "TIME_020", "name": "布洛克斯加", "type": "MINION", "cost": 2, "attack": 12, "health": 12,
     "mechanics": ["CHARGE"]},
    {"id": "CORE_BT_187", "name": "凯恩·日怒", "type": "MINION", "cost": 4, "attack": 3, "health": 5,
     "mechanics": ["CHARGE"]},
    {"id": "JAIL_891", "name": "虚空冲击", "type": "SPELL", "cost": 2,
     "text": "对一个随从造成$3点伤害。如果该随从死亡，获取一张虚空灵魂。"},
    {"id": "TLC_630t", "name": "格里什毒刺虫", "type": "SPELL", "cost": 1,
     "text": "造成$2点伤害。召唤一只2/1并具有突袭的异种虫幼体。"},
    {"id": "CATA_526", "name": "布洛克斯加的奋战", "type": "SPELL", "cost": 2,
     "text": "对所有随从造成$1点伤害。每有一个随从死亡，抽一张牌。"},
    {"id": "EDR_820", "name": "飞龙之眠", "type": "SPELL", "cost": 3,
     "text": "抉择：召唤两个休眠的魔种；或者对所有随从造成$2点伤害。"},
    {"id": "EDR_820a", "name": "渐近的恐惧", "type": "SPELL", "cost": 3,
     "text": "随机召唤两个休眠的魔种。"},
    {"id": "EDR_820b", "name": "觉醒的黑暗", "type": "SPELL", "cost": 3,
     "text": "对所有随从造成$2点伤害。"},
    {"id": "EDR_840", "name": "恐怖收割", "type": "SPELL", "cost": 2,
     "text": "抽一张牌。随机召唤一个休眠的魔种。"},
    {"id": "DINO_136", "name": "盛宴之角", "type": "SPELL", "cost": 4,
     "text": "召唤三只2/1并具有突袭的迅猛龙。流放：使其在本回合中获得攻击时免疫。", "mechanics": ["OUTCAST"]},
    {"id": "JAIL_732", "name": "虚空灵魂", "type": "SPELL", "cost": 1,
     "text": "随机召唤一个法力值消耗为（1）的恶魔。提升你此后的虚空灵魂效果。"},
    {"id": "CATA_528", "name": "海洋咒符", "type": "SPELL", "cost": 1,
     "text": "在你的下个回合开始时，召唤一个3/3并具有嘲讽的纳迦。"},
    {"id": "TIME_020t2", "name": "第一道阿古斯传送门", "type": "SPELL", "cost": 0,
     "text": "为你的对手召唤一个1/1的恶魔。当它死亡时，抽一张牌。"},
    {"id": "GAME_005", "name": "幸运币", "type": "SPELL", "cost": 0,
     "text": "在本回合中，获得一个法力水晶。"},
    {"id": "minion", "name": "测试随从", "type": "MINION", "cost": 2, "attack": 3, "health": 3},
    {"id": "buff", "name": "测试增益", "type": "SPELL", "cost": 1, "text": "使一个随从获得+2/+2。"},
    {"id": "silence", "name": "测试沉默", "type": "SPELL", "cost": 1, "text": "使一个随从沉默。"},
]


@pytest.fixture
def setup():
    state = GameState()
    state.local_id = 1
    state.created = True
    state.players = {1: 2, 2: 3}
    state.player_names = {1: "me", 2: "them"}
    state.entity(2).tags.update(CONTROLLER="1", CURRENT_PLAYER="1", RESOURCES="5", CARDTYPE="PLAYER")
    state.entity(3).tags.update(CONTROLLER="2", CURRENT_PLAYER="0", CARDTYPE="PLAYER")
    state.entity(1).tags.update(TURN="5")
    state.entities[10] = Entity(10, tags={"CARDTYPE": "HERO", "CONTROLLER": "1", "ZONE": "PLAY", "HEALTH": "30", "ATK": "0"})
    state.entities[20] = Entity(20, tags={"CARDTYPE": "HERO", "CONTROLLER": "2", "ZONE": "PLAY", "HEALTH": "30", "ATK": "0"})
    state.options_valid = True
    state.options = [Option(0, "END_TURN", error="INVALID")]
    return state, Policy(Cards(data=DATA))


def hand(state, eid, card_id, targets=None, **tags):
    state.entities[eid] = Entity(eid, card_id, tags={"CONTROLLER": "1", "ZONE": "HAND", "ZONE_POSITION": str(eid), **{k: str(v) for k, v in tags.items()}})
    state.options.append(Option(len(state.options), "POWER", eid, targets=targets or [], has_targets=targets is not None))
    return state.entities[eid]


def minion(state, eid, owner, attack, health, targets=None, **tags):
    state.entities[eid] = Entity(eid, "minion", tags={"CONTROLLER": str(owner), "ZONE": "PLAY", "CARDTYPE": "MINION",
                             "ATK": str(attack), "HEALTH": str(health), **{k: str(v) for k, v in tags.items()}})
    if targets is not None:
        state.options.append(Option(len(state.options), "POWER", eid, targets=targets, has_targets=True))
    return state.entities[eid]


def test_deck_decode_counts_and_format():
    code = "AAECAdO+BQSongaKqgeSqgeTqgcN4fgF3v8G/oMHtpcH550HobEHwLEHkr8Hlb8HxN0Hxt0Hx90HteEHAAA="
    result = decode_deck(code)
    assert result["format"] == 2
    assert sum(count for _, count in result["cards"]) == 30
    assert len(result["heroes"]) == 1


def test_malformed_deck_is_rejected():
    with pytest.raises(ValueError):
        decode_deck("AAAA")


def test_rules_text_normalization():
    assert plain_text("<b>战吼</b>：造成$3点伤害。\n[x]") == "战吼：造成3点伤害。"


def test_missing_cache_downloads_then_uses_local_copy(tmp_path, monkeypatch):
    import urllib.request
    content = json.dumps([{"id": f"CARD_{i}", "dbfId": i, "name": f"Card {i}"} for i in range(1001)]).encode()
    calls = []
    def response(*args, **kwargs):
        calls.append(1)
        return io.BytesIO(content)
    monkeypatch.setattr(urllib.request, "urlopen", response)
    path = tmp_path / "cache" / "cards.json"
    assert len(Cards(path)) == 1001
    assert path.exists()
    assert len(Cards(path)) == 1001
    assert len(calls) == 1


def test_download_failure_does_not_silently_run_without_card_rules(tmp_path, monkeypatch):
    import urllib.request
    def fail(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(RuntimeError, match="首次运行"):
        Cards(tmp_path / "cards.json")
    assert not (tmp_path / "cards.json").exists()


def test_invalid_download_does_not_create_cache(tmp_path, monkeypatch):
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b'{}'))
    with pytest.raises(RuntimeError):
        Cards(tmp_path / "cards.json")
    assert not (tmp_path / "cards.json").exists()


def test_live_tags_override_database(setup):
    s, p = setup
    e = hand(s, 30, "minion", COST=0, ATK=0, HEALTH=8)
    p.cards.enrich(s)
    assert (e.num("COST"), e.num("ATK"), e.num("HEALTH")) == (0, 0, 8)
    assert e.name == "测试随从"


def test_wait_on_opponent_turn(setup):
    s, p = setup
    hand(s, 30, "minion")
    s.entity(2).tags["CURRENT_PLAYER"] = "0"
    assert p.choose(s) is None


def test_wait_on_stale_options(setup):
    s, p = setup
    hand(s, 30, "minion")
    s.options_valid = False
    assert p.choose(s) is None


def test_complete_game_no_action(setup):
    s, p = setup
    s.game.tags["STATE"] = "COMPLETE"
    assert p.choose(s) is None


def test_invalid_option_is_never_played(setup):
    s, p = setup
    hand(s, 30, "TIME_020")
    s.options[-1].error = "REQ_ENOUGH_MANA"
    assert p.choose(s).kind == "end_turn"


def test_never_controls_enemy_entity(setup):
    s, p = setup
    minion(s, 31, 2, 20, 20, [10])
    assert p.choose(s).kind == "end_turn"


def test_immediate_lethal_before_development(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "3"
    minion(s, 30, 1, 3, 4, [20])
    hand(s, 31, "TIME_020")
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("attack", 30, 20)


def test_lethal_damage_never_targets_friendly(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "2"
    own = minion(s, 40, 1, 4, 2)
    hand(s, 30, "TLC_630t", [own.id, 20])
    action = p.choose(s)
    assert action.target == 20


def test_damage_prefers_kill_with_resource_return(setup):
    s, p = setup
    small = minion(s, 40, 2, 3, 3)
    large = minion(s, 41, 2, 5, 8)
    hand(s, 30, "JAIL_891", [small.id, large.id])
    assert p.choose(s).target == small.id


def test_buff_chooses_friendly_target(setup):
    s, p = setup
    own = minion(s, 40, 1, 2, 4)
    foe = minion(s, 41, 2, 7, 7)
    hand(s, 30, "buff", [own.id, foe.id])
    assert p.choose(s).target == own.id


def test_silence_targets_enemy_effects_not_own_taunt(setup):
    s, p = setup
    own = minion(s, 40, 1, 2, 4, TAUNT=1)
    foe = minion(s, 41, 2, 7, 7, TAUNT=1, DEATHRATTLE=1)
    hand(s, 30, "silence", [own.id, foe.id])
    assert p.choose(s).target == foe.id


def test_hero_buff_precedes_attack_for_lethal(setup):
    s, p = setup
    s.entity(10).tags["ATK"] = "3"
    s.entity(20).tags["HEALTH"] = "7"
    s.options.append(Option(1, "POWER", 10, targets=[20], has_targets=True))
    hand(s, 30, "TIME_449")
    action = p.choose(s)
    assert (action.kind, action.source) == ("play", 30)


def test_no_hero_buff_after_attack(setup):
    s, p = setup
    s.entity(10).tags["NUM_ATTACKS_THIS_TURN"] = "1"
    hand(s, 30, "TIME_449")
    assert p.choose(s).kind == "end_turn"


def test_never_suicides_hero(setup):
    s, p = setup
    s.entity(10).tags.update(HEALTH="5", ATK="3")
    minion(s, 40, 2, 6, 3)
    s.options.append(Option(1, "POWER", 10, targets=[40], has_targets=True))
    assert p.choose(s).kind == "end_turn"


def test_low_health_prioritizes_threat_removal_over_portal_rewards(setup):
    s, p = setup
    s.entity(10).tags.update(HEALTH="5", ATK="2")
    minion(s, 40, 2, 2, 1)
    minion(s, 41, 2, 2, 1)
    minion(s, 42, 2, 4, 4)
    portal = minion(s, 43, 2, 1, 1, DEATHRATTLE=1)
    portal.card_id = "TIME_020t2t"
    minion(s, 30, 1, 3, 5, [20, 40, 41, 42, 43])
    minion(s, 31, 1, 3, 2, [20, 40, 41, 42, 43])
    minion(s, 32, 1, 2, 4, TAUNT=1)
    s.options.append(Option(3, "POWER", 10, targets=[20, 40, 41, 42, 43], has_targets=True))
    action = p.choose(s)
    assert action.kind == "attack"
    assert action.target in (40, 41)


def test_low_health_does_not_add_an_enemy_portal_minion(setup):
    s, p = setup
    s.entity(10).tags["HEALTH"] = "5"
    minion(s, 40, 2, 6, 6)
    hand(s, 30, "TIME_020t2")
    assert p.choose(s).kind == "end_turn"


def test_attack_existing_weapon_before_overwriting(setup):
    s, p = setup
    s.entity(10).tags["ATK"] = "2"
    s.entities[50] = Entity(50, "TIME_444", tags={"CONTROLLER": "1", "ZONE": "PLAY", "DURABILITY": "1"})
    s.options.append(Option(1, "POWER", 10, targets=[20], has_targets=True))
    hand(s, 30, "TIME_020t1")
    action = p.choose(s)
    assert (action.kind, action.source) == ("attack", 10)


def test_weapon_replacement_is_allowed_for_immediate_lethal(setup):
    s, p = setup
    s.entity(10).tags["ATK"] = "2"
    s.entity(20).tags["HEALTH"] = "3"
    s.entities[50] = Entity(50, "TIME_444", tags={"CONTROLLER": "1", "ZONE": "PLAY", "DURABILITY": "1"})
    s.options.append(Option(1, "POWER", 10, targets=[20], has_targets=True))
    hand(s, 30, "TIME_020t1")
    action = p.choose(s)
    assert (action.kind, action.source) == ("play", 30)


def test_coin_held_when_no_followup(setup):
    s, p = setup
    s.entity(2).tags["RESOURCES"] = "2"
    hand(s, 30, "GAME_005")
    assert p.choose(s).kind == "end_turn"


def test_coin_unlocks_curve(setup):
    s, p = setup
    s.entity(2).tags["RESOURCES"] = "1"
    hand(s, 30, "GAME_005")
    hand(s, 31, "minion")
    s.options[-1].error = "REQ_ENOUGH_MANA"
    assert p.choose(s).source == 30


def test_aoe_not_used_against_only_own_board(setup):
    s, p = setup
    minion(s, 40, 1, 4, 1)
    minion(s, 41, 1, 5, 1)
    hand(s, 30, "CATA_526")
    assert p.choose(s).kind == "end_turn"


def test_select_aoe_branch_when_it_clears_enemy_board(setup):
    s, p = setup
    for eid in range(40, 44):
        minion(s, eid, 2, 3, 2)
    hand(s, 30, "EDR_820")
    s.entities[31] = Entity(31, "EDR_820a")
    s.entities[32] = Entity(32, "EDR_820b")
    s.options[-1].subs = [Option(0, "SUB", 31), Option(1, "SUB", 32)]
    action = p.choose(s)
    assert (action.source, action.sub_index) == (30, 1)


def test_select_summon_branch_on_empty_board(setup):
    s, p = setup
    hand(s, 30, "EDR_820")
    s.entities[31] = Entity(31, "EDR_820a")
    s.entities[32] = Entity(32, "EDR_820b")
    s.options[-1].subs = [Option(0, "SUB", 31), Option(1, "SUB", 32)]
    assert p.choose(s).sub_index == 0


def test_draw_burn_penalty(setup):
    s, p = setup
    for eid in range(30, 40):
        hand(s, eid, "minion")
    assert p._draw_value(s, 3) < 0


def test_board_full_rejects_summon(setup):
    s, p = setup
    for eid in range(40, 47):
        minion(s, eid, 1, 3, 3)
    hand(s, 30, "JAIL_732")
    assert p.choose(s).kind == "end_turn"


def test_clear_zero_cost_edge_before_outcast_rushers(setup):
    s, p = setup
    s.entity(2).tags["RESOURCES"] = "4"
    minion(s, 40, 2, 5, 1)
    hand(s, 30, "TIME_020t2", ZONE_POSITION=1)
    hand(s, 31, "DINO_136", ZONE_POSITION=2)
    hand(s, 32, "EDR_840", ZONE_POSITION=3)
    action = p.choose(s)
    assert action.source == 30
    assert "激活流放" in action.reason


def test_outcast_setup_respects_combined_mana_budget(setup):
    s, p = setup
    s.entity(2).tags["RESOURCES"] = "4"
    minion(s, 40, 2, 5, 1)
    hand(s, 30, "EDR_840", ZONE_POSITION=1)
    hand(s, 31, "DINO_136", ZONE_POSITION=2)
    hand(s, 32, "TIME_449", ZONE_POSITION=3)
    p.cards.enrich(s)
    assert p._outcast_setup(s, s.entity(30))[0] == 0


def test_attack_plan_breaks_shield_with_small_attacker(setup):
    s, p = setup
    minion(s, 40, 2, 0, 6, TAUNT=1, DIVINE_SHIELD=1)
    minion(s, 30, 1, 1, 3, [40])
    minion(s, 31, 1, 6, 6, [40])
    plan = p._attack_plan(s, s.options[1:])
    assert plan[0] == (30, 40)


def test_attack_plan_clears_taunt_before_face_lethal(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "5"
    minion(s, 40, 2, 0, 2, TAUNT=1)
    minion(s, 30, 1, 2, 3, [40])
    minion(s, 31, 1, 5, 6, [40])
    plan = p._attack_plan(s, s.options[1:])
    assert plan == ((30, 40), True)


def test_rush_does_not_plan_illegal_face_attack(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "5"
    minion(s, 40, 2, 0, 2, TAUNT=1)
    minion(s, 30, 1, 2, 3, [40])
    minion(s, 31, 1, 5, 6, [40], RUSH=1, JUST_PLAYED=1)
    plan = p._attack_plan(s, s.options[1:])
    assert plan and plan[1] is False


def test_mulligan_keeps_one_early_weapon_and_curve(setup):
    s, p = setup
    for eid, card_id in [(30, "TIME_444"), (31, "TIME_444"), (32, "EDR_840"), (33, "TIME_449")]:
        hand(s, eid, card_id)
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 31, 32, 33])
    assert p.mulligan(s, choice) == [31, 33]


def test_mulligan_drops_unknown_and_opponent_entities(setup):
    s, p = setup
    hand(s, 30, "TIME_449")
    s.entities[40] = Entity(40, "TIME_449", tags={"CONTROLLER": "2", "ZONE": "HAND"})
    s.entities[41] = Entity(41, tags={"CONTROLLER": "1", "ZONE": "DECK"})
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 40, 41])
    assert p.mulligan(s, choice) == [30]


def test_discover_uses_candidate_rules(setup):
    s, p = setup
    for eid in range(40, 44):
        minion(s, eid, 2, 3, 2)
    s.entities[31] = Entity(31, "EDR_820a")
    s.entities[32] = Entity(32, "EDR_820b")
    s.choices[5] = Choice(5, "me", "GENERAL", minimum=1, entities=[31, 32])
    action = p.choose(s)
    assert (action.kind, action.choice_index, action.source) == ("choice", 1, 32)


def add_card(policy, **card):
    policy.cards.by_id[card["id"]] = card


def test_arena_mulligan_builds_234_curve_with_coin(setup):
    s, p = setup
    s.game_type = "GT_ARENA"
    for eid, cost in ((30, 2), (31, 3), (32, 4)):
        add_card(p, id=f"curve{cost}", type="MINION", cost=cost, attack=cost, health=cost + 1)
        hand(s, eid, f"curve{cost}")
    hand(s, 33, "EDR_840")
    choice = Choice(1, "me", "MULLIGAN", entities=[30, 31, 32, 33])
    assert p.mulligan(s, choice) == [33]


def test_arena_mulligan_does_not_keep_four_without_coin(setup):
    s, p = setup
    s.game_type = "GT_UNDERGROUND"
    for eid, cost in ((30, 2), (31, 3), (32, 4)):
        add_card(p, id=f"curve{cost}", type="MINION", cost=cost, attack=cost, health=cost + 1)
        hand(s, eid, f"curve{cost}")
    assert p.mulligan(s, Choice(1, "me", "MULLIGAN", entities=[30, 31, 32])) == [32]


def test_arena_mulligan_throws_cheap_draw_and_big_minion_without_opening_board(setup):
    s, p = setup
    p.strategy = "arena"
    hand(s, 30, "EDR_840")
    hand(s, 31, "CORE_YOP_001")
    hand(s, 32, "CORE_BT_187")
    assert p.mulligan(s, Choice(1, "me", "MULLIGAN", entities=[30, 31, 32])) == [30, 31, 32]


def test_battlecry_minion_aoe_cannot_ignore_own_board_losses(setup):
    s, p = setup
    add_card(p, id="aoe_minion", type="MINION", cost=2, attack=1, health=1,
             text="战吼：对所有其他随从造成2点伤害。")
    for eid in range(40, 44):
        minion(s, eid, 1, 5, 2)
    hand(s, 30, "aoe_minion")
    assert p.choose(s).kind == "end_turn"


def test_battlecry_aoe_prioritizes_survival_over_larger_vanilla_minion(setup):
    s, p = setup
    s.entity(10).tags["HEALTH"] = "7"
    add_card(p, id="aoe_minion", type="MINION", cost=4, attack=2, health=2,
             text="战吼：对所有敌方随从造成2点伤害。")
    add_card(p, id="large", type="MINION", cost=5, attack=6, health=7)
    for eid in range(40, 44):
        minion(s, eid, 2, 3, 2)
    hand(s, 30, "aoe_minion")
    hand(s, 31, "large")
    action = p.choose(s)
    assert action.source == 30
    assert "战吼群体伤害" in action.reason


def test_direct_self_damage_battlecry_does_not_kill_our_hero(setup):
    s, p = setup
    s.entity(10).tags["HEALTH"] = "3"
    add_card(p, id="selfharm", type="MINION", cost=1, attack=3, health=2,
             text="战吼：对你的英雄造成3点伤害。")
    hand(s, 30, "selfharm")
    assert p.choose(s).kind == "end_turn"


def test_all_character_aoe_lethal_checks_both_heroes(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "3"
    add_card(p, id="hellfire", type="SPELL", cost=4, text="对所有角色造成3点伤害。")
    hand(s, 30, "hellfire")
    action = p.choose(s)
    assert action.source == 30 and "斩杀" in action.reason
    s.entity(10).tags["HEALTH"] = "3"
    assert p.choose(s).kind == "end_turn"


def test_battlecry_draw_accounts_for_burning_cards(setup):
    s, p = setup
    add_card(p, id="drawer", type="MINION", cost=3, attack=2, health=2, text="战吼：抽三张牌。")
    draw_minion = hand(s, 30, "drawer")
    p.cards.enrich(s)
    low_hand_score = p._play_value(draw_minion, s)[0]
    for eid in range(31, 40):
        hand(s, eid, "TIME_449")
    high_hand_score = p._play_value(draw_minion, s)[0]
    assert low_hand_score > high_hand_score + 15


def quantum(state, policy, eid=40, owner=2, health=9, targets=None, **tags):
    add_card(policy, id="TIME_060", type="MINION", cost=3, attack=4, health=9,
             text="本随从受到的所有伤害翻倍。")
    entity = minion(state, eid, owner, 4, health, targets, **tags)
    entity.card_id = "TIME_060"
    return entity


def test_quantum_damage_uses_live_health_silence_shield_and_immunity(setup):
    s, p = setup
    unit = quantum(s, p, DAMAGE=5)
    assert unit.health == 4
    assert p.incoming_damage(unit, 2) == 4
    unit.tags["SILENCED"] = "1"
    assert p.incoming_damage(unit, 2) == 2
    unit.tags.update(SILENCED="0", DIVINE_SHIELD="1")
    assert p.incoming_damage(unit, 2) == 0
    unit.tags.update(DIVINE_SHIELD="0", IMMUNE="1")
    assert p.incoming_damage(unit, 2) == 0


def test_quantum_spell_and_aoe_kill_predictions_double_damage(setup):
    s, p = setup
    unit = quantum(s, p, health=5)
    spell = hand(s, 30, "JAIL_891", [40])
    p.cards.enrich(s)
    assert "完成解场" in p._target_value(spell, unit, s)[1] or "消灭" in p._target_value(spell, unit, s)[1]
    add_card(p, id="aoe3", type="SPELL", cost=4, text="对所有敌方随从造成3点伤害。")
    aoe = hand(s, 31, "aoe3")
    assert "敌方 1" in p._aoe_value(aoe, s)[1]
    unit.tags["SILENCED"] = "1"
    assert "敌方 0" in p._aoe_value(aoe, s)[1]


def test_quantum_retaliation_can_kill_our_nine_health_minion(setup):
    s, p = setup
    own = quantum(s, p, eid=30, owner=1, targets=[40])
    enemy = minion(s, 40, 2, 5, 4)
    unsilenced = p._attack_value(own, enemy, s)[0]
    own.tags["SILENCED"] = "1"
    silenced = p._attack_value(own, enemy, s)[0]
    assert silenced > unsilenced + 5


def test_quantum_attack_search_clears_doubled_damage_taunt_before_lethal(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "5"
    unit = quantum(s, p, TAUNT=1)
    minion(s, 30, 1, 5, 6, [40])
    minion(s, 31, 1, 5, 6, [40])
    assert p._attack_plan(s, s.options[1:])[1] is True
    unit.tags["SILENCED"] = "1"
    assert p._attack_plan(s, s.options[1:])[1] is False


def test_passive_adjacent_attack_damage_is_not_available_on_play(setup):
    s, p = setup
    add_card(p, id="VAC_532", type="MINION", cost=2, attack=1, health=4,
             text="在相邻的随从攻击后，随机对一个敌人造成1点伤害。")
    entity = hand(s, 30, "VAC_532")
    p.cards.enrich(s)
    assert p.damage(entity, s) == 0


def python_card(policy):
    add_card(policy, id="BE_566", type="MINION", cost=1, attack=3, health=3,
             text="战吼：选择一张你的手牌洗入你的牌库，其法力值消耗减少（1）点。")


def test_python_real_arena_turn_three_can_use_remaining_mana_after_hero_clear(setup):
    s, p = setup
    python_card(p)
    p.strategy = "balanced"
    s.game_type = "GT_ARENA"
    s.entity(2).tags.update(RESOURCES="2", RESOURCES_USED="1")
    add_card(p, id="EDR_950", type="MINION", cost=3, attack=2, health=3, text="战吼：抽一张牌。")
    add_card(p, id="TTN_733", type="MINION", cost=3, attack=2, health=4, mechanics=["RUSH"])
    add_card(p, id="VAC_532", type="MINION", cost=2, attack=1, health=4)
    # Real option state after the hero cleared the opposing 1/1: axe, python,
    # scout, worg, cannoneer. Previously every legal target scored about -88.
    hand(s, 45, "TIME_020t1")
    hand(s, 36, "EDR_950")
    hand(s, 54, "TTN_733")
    hand(s, 49, "VAC_532")
    hand(s, 62, "BE_566", [45, 36, 54, 49])
    s.options = [s.options[0], s.options[-1]]  # Only the one-mana play is legal.
    action = p.choose(s)
    assert (action.kind, action.source) == ("play", 62)
    assert action.target in (36, 54)
    assert "洗回" in action.reason


def test_python_prefers_duplicate_high_cost_card_and_keeps_affordable_followup(setup):
    s, p = setup
    python_card(p)
    s.entity(2).tags["RESOURCES"] = "3"
    add_card(p, id="large", type="MINION", cost=7, attack=7, health=7)
    hand(s, 31, "minion")
    hand(s, 32, "large")
    hand(s, 33, "large")
    hand(s, 30, "BE_566", [31, 32, 33])
    s.options = [s.options[0], s.options[-1]]
    action = p.choose(s)
    assert action.source == 30 and action.target in (32, 33)


@pytest.mark.parametrize("protected", ["TIME_020t1", "TIME_020", "TIME_020t2"])
def test_python_does_not_shuffle_away_a_key_portal_combo_piece(setup, protected):
    s, p = setup
    python_card(p)
    hand(s, 31, protected)
    hand(s, 30, "BE_566", [31])
    s.options = [s.options[0], s.options[-1]]
    assert p.choose(s).kind == "end_turn"


def test_python_rejects_wrong_zone_enemy_or_self_targets(setup):
    s, p = setup
    python_card(p)
    minion(s, 31, 1, 2, 3)
    s.entities[32] = Entity(32, "minion", tags={"ZONE": "HAND", "CONTROLLER": "2"})
    hand(s, 30, "BE_566", [30, 31, 32])
    assert p.choose(s).kind == "end_turn"


def test_python_requires_legal_target_when_other_hand_cards_exist(setup):
    s, p = setup
    python_card(p)
    hand(s, 31, "minion")
    hand(s, 30, "BE_566")
    s.options = [s.options[0], s.options[-1]]
    assert p.choose(s).kind == "end_turn"


def test_python_can_be_played_as_last_hand_card_if_client_allows_no_target(setup):
    s, p = setup
    python_card(p)
    hand(s, 30, "BE_566")
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("play", 30, 0)


def barrage_card(policy):
    add_card(policy, id="WW_405", type="SPELL", cost=4,
             text="造成6点伤害，分配到生命值最低的敌人身上。", mechanics=["ImmuneToSpellpower"])


def test_barrage_real_turn_seventeen_clears_two_threats_instead_of_developing_quantum(setup):
    s, p = setup
    p.strategy = "balanced"
    s.entity(10).tags["HEALTH"] = "13"
    s.entity(20).tags["HEALTH"] = "22"
    barrage_card(p)
    add_card(p, id="BE_264", type="MINION", cost=3, attack=3, health=2,
             text="流放，亡语：随机获取一张流放牌。", mechanics=["DEATHRATTLE"])
    blind = minion(s, 40, 2, 3, 2, DEATHRATTLE=1)
    blind.card_id = "BE_264"
    minion(s, 41, 2, 3, 2)
    minion(s, 42, 2, 4, 4)
    add_card(p, id="TIME_060", type="MINION", cost=3, attack=4, health=9,
             text="本随从受到的所有伤害翻倍。")
    hand(s, 30, "WW_405")
    hand(s, 31, "TIME_060")
    action = p.choose(s)
    assert action.source == 30
    assert "清除2个" in action.reason


def test_barrage_does_not_claim_lethal_through_a_new_deathrattle_body(setup):
    s, p = setup
    s.entity(20).tags["HEALTH"] = "5"
    barrage_card(p)
    add_card(p, id="spawner", type="MINION", cost=1, attack=1, health=1,
             text="亡语：召唤一个8/8的随从。", mechanics=["DEATHRATTLE"])
    enemy = minion(s, 40, 2, 1, 1, DEATHRATTLE=1)
    enemy.card_id = "spawner"
    spell = hand(s, 30, "WW_405")
    p.cards.enrich(s)
    score, reason = p._play_value(spell, s)
    assert score < 1000 and "未知亡语" in reason
    enemy.tags["DEATHRATTLE"] = "0"
    assert p._play_value(spell, s)[0] >= 1000


def test_barrage_ties_with_divine_shield_cannot_promise_face_lethal(setup):
    s, p = setup
    s.entity(20).tags.update(HEALTH="1", ARMOR="5")
    barrage_card(p)
    minion(s, 40, 2, 1, 1, DIVINE_SHIELD=1)
    spell = hand(s, 30, "WW_405")
    p.cards.enrich(s)
    assert p._play_value(spell, s)[0] < 1000
    s.entity(40).tags["ZONE"] = "GRAVEYARD"
    assert p._play_value(spell, s)[0] >= 1000


def test_barrage_cannot_damage_an_immune_lowest_health_enemy(setup):
    s, p = setup
    barrage_card(p)
    minion(s, 40, 2, 1, 1, IMMUNE=1)
    hand(s, 30, "WW_405")
    assert p.choose(s).kind == "end_turn"


def test_barrage_applies_quantum_damage_multiplier_and_live_silence(setup):
    s, p = setup
    barrage_card(p)
    target = quantum(s, p)
    spell = hand(s, 30, "WW_405")
    p.cards.enrich(s)
    assert "清除1个" in p._play_value(spell, s)[1]
    target.tags["SILENCED"] = "1"
    assert "清除0个" in p._play_value(spell, s)[1]


def test_coil_carrier_does_not_invent_immediate_draw_or_burn_at_full_hand(setup):
    s, p = setup
    add_card(p, id="BE_150", type="MINION", cost=2, attack=3, health=2,
             text="战吼：发现一张法术牌并置于你的牌库顶，其法力值消耗减少（2）点。")
    unit = hand(s, 30, "BE_150")
    p.cards.enrich(s)
    value = p._play_value(unit, s)[0]
    for eid in range(31, 40):
        hand(s, eid, "TIME_449")
    assert p._play_value(unit, s)[0] == value
    assert "不当作立即抽牌" in p._play_value(unit, s)[1]


def cold_omen(policy):
    add_card(policy, id="BE_201", type="SPELL", cost=3,
             text="冻结一个敌人。随机召唤一个法力值消耗为（5）的随从并冻结该随从。")


def test_cold_omen_freezes_a_real_unfrozen_enemy_threat(setup):
    s, p = setup
    cold_omen(p)
    s.entity(10).tags["HEALTH"] = "7"
    minion(s, 40, 2, 7, 7)
    minion(s, 41, 2, 8, 8, FROZEN=1)
    minion(s, 42, 2, 0, 5)
    hand(s, 30, "BE_201", [20, 40, 41, 42])
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("play", 30, 40)
    assert "未知" in action.reason and "冻结当前有攻击力" in action.reason


def test_cold_omen_gives_no_additional_freeze_value_for_frozen_or_attackless_targets(setup):
    s, p = setup
    cold_omen(p)
    spell = hand(s, 30, "BE_201")
    frozen = minion(s, 40, 2, 8, 8, FROZEN=1)
    passive = minion(s, 41, 2, 0, 6)
    friendly = minion(s, 42, 1, 8, 8)
    assert p._target_value(spell, frozen, s)[0] == 0
    assert p._target_value(spell, passive, s)[0] == 0
    assert p._target_value(spell, friendly, s)[0] < 0


def test_cold_omen_has_no_random_body_value_when_our_board_is_full(setup):
    s, p = setup
    cold_omen(p)
    spell = hand(s, 30, "BE_201")
    for eid in range(40, 47):
        minion(s, eid, 1, 1, 1)
    assert p._play_value(spell, s)[0] == 0


def kraken_card(policy):
    add_card(policy, id="TTN_754", type="MINION", cost=3, attack=2, health=5,
             text="战吼：消灭一个友方随从。亡语：召唤一个被消灭随从的复制。", mechanics=["DEATHRATTLE"])


def test_kraken_uses_attack_before_sacrificing_a_ready_friendly_minion(setup):
    s, p = setup
    kraken_card(p)
    minion(s, 31, 1, 4, 5, [20], DAMAGE=4)
    hand(s, 30, "TTN_754", [31])
    action = p.choose(s)
    assert (action.kind, action.source) == ("attack", 31)


def test_kraken_protects_a_wounded_minion_that_already_attacked(setup):
    s, p = setup
    kraken_card(p)
    minion(s, 31, 1, 6, 6, DAMAGE=5, NUM_ATTACKS_THIS_TURN=1, EXHAUSTED=1)
    minion(s, 32, 1, 1, 1, EXHAUSTED=1)
    minion(s, 40, 2, 3, 3)
    hand(s, 30, "TTN_754", [31, 32])
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("play", 30, 31)


def test_kraken_does_not_sacrifice_a_healthy_larger_body_or_enemy(setup):
    s, p = setup
    kraken_card(p)
    minion(s, 31, 1, 7, 7, EXHAUSTED=1)
    minion(s, 40, 2, 7, 7)
    hand(s, 30, "TTN_754", [31, 40])
    assert p.choose(s).kind == "end_turn"


def test_kraken_preserves_needed_taunt_and_does_not_invent_deathrattle_value(setup):
    s, p = setup
    kraken_card(p)
    s.entity(10).tags["HEALTH"] = "3"
    minion(s, 31, 1, 1, 5, TAUNT=1)
    minion(s, 32, 1, 1, 1, DEATHRATTLE=1)
    minion(s, 40, 2, 10, 10)
    hand(s, 30, "TTN_754", [31, 32])
    assert p.choose(s).kind == "end_turn"


def test_kraken_requires_legal_friendly_target_unless_board_is_empty(setup):
    s, p = setup
    kraken_card(p)
    hand(s, 30, "TTN_754")
    assert p.choose(s).source == 30
    minion(s, 31, 1, 1, 1)
    assert p.choose(s).kind == "end_turn"


def heat_wave_position(setup):
    """Fourth live game, global turn 4 / option 4, before the mistaken face hit."""
    s, p = setup
    p.strategy = "balanced"
    s.entity(2).tags["RESOURCES"] = "2"
    s.game.tags["TURN"] = "4"
    add_card(p, id="WW_377", name="热浪来袭", type="SPELL", cost=2,
             text="对一个敌方随从及其相邻随从造成2点伤害。快枪：改为对所有敌人。")
    add_card(p, id="END_022", name="时光扭曲先知", type="MINION", cost=1, attack=1, health=3,
             text="受伤时拥有法术伤害+2。")
    rabbit = minion(s, 48, 1, 1, 3, [20, 13], DAMAGE=1)
    prophet = minion(s, 13, 2, 1, 3)
    prophet.card_id = "END_022"
    spell = hand(s, 53, "WW_377", [13])
    p.cards.enrich(s)
    return s, p, rabbit, prophet, spell


def test_live_turn4_attack_then_heat_wave_clears_prophet_instead_of_face(setup):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("attack", 48, 13)
    assert "补刀" in action.reason
    # Model only the known physical exchange; recompute after the actual packet.
    rabbit.tags.update(DAMAGE="2", NUM_ATTACKS_THIS_TURN="1")
    prophet.tags.update(DAMAGE="1", SPELLPOWER="2")
    s.options = [o for o in s.options if o.entity_id != 48]
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("play", 53, 13)


@pytest.mark.parametrize("failure", ["mana", "illegal_spell", "missing_target", "illegal_attack"])
def test_attack_followup_requires_both_legal_actions_and_current_mana(setup, failure):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    if failure == "mana": s.entity(2).tags["RESOURCES"] = "1"
    if failure == "illegal_spell": s.options[-1].error = "REQ_ENOUGH_MANA"
    if failure == "missing_target": s.options[-1].targets = [20]
    if failure == "illegal_attack": s.options[1].error = "REQ_EXHAUSTED"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None


@pytest.mark.parametrize("text", ["随机对一个敌人造成2点伤害。", "如果你的手牌中有龙牌，则造成2点伤害。",
                                  "在你的下个回合开始时，造成2点伤害。"])
def test_attack_followup_never_assumes_random_conditional_or_delayed_damage(setup, text):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    add_card(p, id="uncertain", type="SPELL", cost=2, text=text)
    spell.card_id = "uncertain"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None


def test_attack_followup_handles_shield_then_rejects_immune_and_lethal_retaliation(setup):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    prophet.tags.update(DIVINE_SHIELD="1")
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None  # Shield + 3 HP > two damage.
    prophet.tags["HEALTH"] = "2"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is not None
    prophet.tags["IMMUNE"] = "1"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None
    prophet.tags.update(IMMUNE="0", DIVINE_SHIELD="0", HEALTH="3", ATK="2")
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None  # Rabbit dies before follow-up.


def test_attack_followup_never_promotes_hero_suicide_or_random_attack(setup):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    hero = s.entity(10)
    hero.tags.update(ATK="1", HEALTH="1")
    s.options.append(Option(len(s.options), "POWER", 10, targets=[13], has_targets=True))
    assert p._attack_damage_followup(s, Action("attack", 10, 13)) is None
    rabbit.tags["FORGETFUL"] = "1"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None


def test_attack_followup_rejects_poison_retaliation_and_unknown_deathrattle(setup):
    s, p, rabbit, prophet, spell = heat_wave_position(setup)
    prophet.tags["POISONOUS"] = "1"
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None
    prophet.tags.update(POISONOUS="0", DEATHRATTLE="1")
    assert p._attack_damage_followup(s, Action("attack", 48, 13)) is None


def yogg_position(setup):
    s, p = setup
    add_card(p, id="YOG_516", name="脱困古神尤格-萨隆", type="MINION", cost=9,
             attack=7, health=5, mechanics=["TITAN"], text="泰坦。在本随从使用一个技能后，随机施放两个法术。")
    for cid, name, text in [
        ("YOG_516t", "混沌统治", "夺取一个敌方随从的控制权。"),
        ("YOG_516t2", "诱引狂乱", "迫使每个敌方随从分别随机攻击一个敌方随从。"),
        ("YOG_516t3", "触须攒聚", "用1/1的混乱触须填满你的手牌。"),
    ]:
        add_card(p, id=cid, name=name, type="SPELL", cost=0, text=text)
    yogg = minion(s, 30, 1, 7, 5)
    yogg.card_id = "YOG_516"
    for eid, cid in [(31, "YOG_516t"), (32, "YOG_516t2"), (33, "YOG_516t3")]:
        s.entities[eid] = Entity(eid, cid, tags={"CONTROLLER": "1", "ZONE": "SETASIDE"})
    # Indices deliberately differ from display positions; keep the server index.
    option = Option(7, "POWER", 30, subs=[
        Option(2, "SUB", 31, has_targets=True), Option(5, "SUB", 32), Option(8, "SUB", 33)])
    s.options.append(option)
    p.cards.enrich(s)
    return s, p, yogg, option


def test_yogg_steals_biggest_legal_threat_as_titan_not_attack(setup):
    s, p, yogg, option = yogg_position(setup)
    minion(s, 40, 2, 8, 8)
    minion(s, 41, 2, 1, 1)
    option.subs[0].targets = [40, 41]
    action = p.choose(s)
    assert (action.kind, action.source, action.sub_index, action.target) == ("titan", 30, 2, 40)
    assert action.option_index == 7
    assert all(a.source != 30 or a.kind != "attack" for a in p.last_candidates)
    assert "随机法术不计" in action.reason and action.score < 1000


def test_yogg_random_brawl_can_outweigh_steal_on_wide_board_but_never_claims_clear(setup):
    s, p, yogg, option = yogg_position(setup)
    for eid in range(40, 44): minion(s, eid, 2, 4, 4)
    option.subs[0].targets = list(range(40, 44))
    action = p.choose(s)
    assert (action.kind, action.sub_index, action.target) == ("titan", 5, 0)
    assert "不保证清场" in action.reason and action.score < 1000


def test_yogg_tentacles_use_real_hand_space_and_do_not_charge_fatigue(setup):
    s, p, yogg, option = yogg_position(setup)
    s.entities[90] = Entity(90, "minion", tags={"ZONE": "GRAVEYARD", "CONTROLLER": "1"})
    action = p.choose(s)
    assert (action.kind, action.sub_index) == ("titan", 8)
    first = action.score
    s.entity(2).tags["FATIGUE"] = "100"
    assert p.choose(s).score == first
    s.entity(2).tags["RESOURCES"] = "0"
    assert p.choose(s).score < first
    for eid in range(100, 110):
        s.entities[eid] = Entity(eid, "minion", tags={"ZONE": "HAND", "CONTROLLER": "1"})
    assert p.choose(s).kind == "end_turn"


def test_yogg_rejects_invalid_or_unknown_abilities_without_falling_back_to_attack(setup):
    s, p, yogg, option = yogg_position(setup)
    option.targets = [20]  # Parent targets must not leak into attack planning.
    option.subs[1].error = "REQ_EXHAUSTED"
    option.subs[2].error = "REQ_EXHAUSTED"
    assert p.choose(s).kind == "end_turn"  # Steal has no legal target.
    option.subs[0].targets = [10]  # Friendly hero is never a control target.
    assert p.choose(s).kind == "end_turn"
    option.subs[2].error = "NONE"
    s.entity(33).card_id = "UNKNOWN_TITAN_SKILL"
    assert p.choose(s).kind == "end_turn"


def test_yogg_main_option_and_local_control_must_be_legal(setup):
    s, p, yogg, option = yogg_position(setup)
    option.error = "REQ_EXHAUSTED"
    assert p.choose(s).kind == "end_turn"
    option.error = "NONE"
    yogg.tags["CONTROLLER"] = "2"
    assert p.choose(s).kind == "end_turn"


def test_yogg_control_does_not_get_death_reward_or_fit_into_full_board(setup):
    s, p, yogg, option = yogg_position(setup)
    enemy = minion(s, 40, 2, 1, 1)
    option.subs[0].targets = [40]
    ability = s.entity(31)
    ordinary = p._yogg_ability_value(ability, enemy, s)[0]
    enemy.card_id = "TIME_020t5t"
    assert p._yogg_ability_value(ability, enemy, s)[0] == ordinary
    for eid in range(50, 56): minion(s, eid, 1, 1, 1)
    assert p._yogg_ability_value(ability, enemy, s)[0] < 0


def test_yogg_brawl_does_not_assume_shields_immunity_or_deathrattles_are_removed(setup):
    s, p, yogg, option = yogg_position(setup)
    minion(s, 40, 2, 8, 8, DIVINE_SHIELD=1)
    minion(s, 41, 2, 8, 8, IMMUNE=1)
    minion(s, 42, 2, 8, 8, DEATHRATTLE=1)
    assert p._yogg_ability_value(s.entity(32), None, s)[0] == 0


def test_yogg_normal_legal_attack_after_abilities_is_still_supported(setup):
    s, p, yogg, option = yogg_position(setup)
    option.subs = []
    option.targets = [20]
    option.has_targets = True
    s.entity(20).tags["HEALTH"] = "7"
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("attack", 30, 20)


def test_garden_guardian_only_transforms_friendly_treant_and_counts_replacement(setup):
    s, p = setup
    add_card(p, id="TTN_927", name="护园森灵", type="MINION", cost=3, attack=3, health=4,
             text="战吼：将一个友方树人变形成为5/5并具有嘲讽的古树。")
    add_card(p, id="TREANT", name="树人", type="MINION", cost=2, attack=2, health=2)
    treant = minion(s, 40, 1, 2, 2); treant.card_id = "TREANT"
    enemy = minion(s, 41, 2, 8, 8); enemy.card_id = "TREANT"
    non_tree = minion(s, 42, 1, 1, 1)
    source = hand(s, 30, "TTN_927", [40, 41, 42])
    action = p.choose(s)
    assert (action.kind, action.source, action.target) == ("play", 30, 40)
    small = p._target_value(source, treant, s)[0]
    treant.tags.update(ATK="8", HEALTH="8")
    assert p._target_value(source, treant, s)[0] < 0 < small
    assert p._target_value(source, enemy, s)[0] < -90
    assert p._target_value(source, non_tree, s)[0] < -90


def test_doom_cultist_does_not_sacrifice_ready_friendly_board_as_random_enemy_removal(setup):
    s, p = setup
    s.entity(2).tags["RESOURCES"] = "8"
    add_card(p, id="TIME_EVENT_301", name="灭世信徒", type="MINION", cost=8, attack=8, health=8,
             text="战吼：随机消灭一个其他随从。你手牌中每有一张龙牌，重复一次。")
    minion(s, 40, 1, 8, 8, [20])
    minion(s, 41, 2, 1, 1)
    source = hand(s, 30, "TIME_EVENT_301")
    action = p.choose(s)
    assert action.kind == "attack" and action.source == 40
    assert p._play_value(source, s)[0] < 0
    # With no friendly victim the current single enemy can be removed.
    s.entities[40].tags["ZONE"] = "GRAVEYARD"
    assert p._play_value(source, s)[0] > 0


def test_doom_cultist_dragon_repeats_do_not_assume_unknown_deathrattle_pool(setup):
    s, p = setup
    add_card(p, id="TIME_EVENT_301", type="MINION", cost=8, attack=8, health=8,
             text="战吼：随机消灭一个其他随从。你手牌中每有一张龙牌，重复一次。")
    add_card(p, id="DRAGON", type="MINION", cost=9, attack=8, health=8, races=["DRAGON"])
    source = hand(s, 30, "TIME_EVENT_301")
    minion(s, 40, 2, 8, 8, DEATHRATTLE=1)
    minion(s, 41, 2, 8, 8)
    p.cards.enrich(s)
    without = p._play_value(source, s)[0]
    hand(s, 31, "DRAGON")
    p.cards.enrich(s)
    assert p._play_value(source, s)[0] == without


def test_favor_card_keeps_damage_draw_and_armor_after_hero_already_attacked(setup):
    s, p = setup
    add_card(p, id="END_007", name="发挥优势", type="SPELL", cost=2,
             text="造成1点伤害。在本回合中，使你的英雄获得+1攻击力。抽1张牌。获得1点护甲值。")
    s.entity(10).tags["NUM_ATTACKS_THIS_TURN"] = "1"
    minion(s, 40, 2, 4, 1)
    source = hand(s, 30, "END_007", [40, 20, 10])
    action = p.choose(s)
    assert (action.kind, action.target) == ("play", 40)
    spent = p._play_value(source, s)[0]
    assert spent == pytest.approx(1 + p._draw_value(s, 1) + .45)
    s.entity(10).tags["NUM_ATTACKS_THIS_TURN"] = "0"
    assert p._play_value(source, s)[0] > spent


@pytest.mark.parametrize("forge_first", [False, True])
def test_live_deep027_duplicate_power_keeps_normal_choose_one_not_forge(forge_first, setup):
    s, p = setup
    add_card(p, id="DEEP_027", name="暗石守卫", type="MINION", cost=4, attack=6, health=8,
             mechanics=["CHOOSE_ONE", "FORGE", "TAUNT"],
             text="嘲讽。抉择：弃两张牌；或者摧毁你的一个法力水晶。锻造：无需弃牌或摧毁。")
    for cid, name, text in [("DEEP_027a", "碎裂形态", "弃两张牌。"), ("DEEP_027b", "法力裂解", "摧毁你的一个法力水晶。")]:
        add_card(p, id=cid, name=name, type="SPELL", cost=4, text=text)
    hand(s, 70, "DEEP_027", FORGE=1, DECK_ACTION_COST=2)
    s.entities[71] = Entity(71, "DEEP_027a", tags={"CONTROLLER": "1", "ZONE": "SETASIDE"})
    s.entities[72] = Entity(72, "DEEP_027b", tags={"CONTROLLER": "1", "ZONE": "SETASIDE"})
    normal = Option(6, "POWER", 70, subs=[Option(0, "SUB", 71), Option(1, "SUB", 72)])
    forge = Option(7, "POWER", 70)
    s.options = [s.options[0]] + ([forge, normal] if forge_first else [normal, forge])
    action = p.choose(s)
    assert (action.kind, action.source) == ("play", 70)
    assert action.option_index == 6
    assert action.sub_index in (0, 1)
    assert all(a.source != 70 or a.sub_index in (0, 1) for a in p.last_candidates)
    normal.error = "REQ_ENOUGH_MANA"
    assert p.choose(s).kind == "end_turn"  # Legal forge is not a normal play fallback.


def test_ambiguous_tradeable_duplicate_main_options_are_not_guessed(setup):
    s, p = setup
    card = hand(s, 30, "minion", TRADEABLE=1, DECK_ACTION_COST=1)
    s.options.append(Option(8, "POWER", 30))
    assert p.choose(s).kind == "end_turn"
    s.options.pop()
    assert p.choose(s).source == card.id  # One normal main is still supported.


def dark_guardian_cost_position(setup):
    s, p = setup
    add_card(p, id="DEEP_027", name="暗石守卫", type="MINION", cost=4, attack=6, health=8,
             mechanics=["CHOOSE_ONE", "FORGE", "TAUNT"])
    for eid, cid in [(71, "DEEP_027a"), (72, "DEEP_027b")]:
        add_card(p, id=cid, type="SPELL", cost=4)
        s.entities[eid] = Entity(eid, cid, tags={"ZONE": "SETASIDE", "CONTROLLER": "1"})
    source = hand(s, 70, "DEEP_027")
    s.options[-1] = Option(6, "POWER", 70, subs=[Option(0, "SUB", 71), Option(1, "SUB", 72)])
    p.cards.enrich(s)
    return s, p, source


def test_dark_guardian_empty_hand_discard_has_no_loss_and_excludes_source(setup):
    s, p, source = dark_guardian_cost_position(setup)
    assert p._dark_guardian_cost(s.entity(71), source, s)[0] == 0
    action = p.choose(s)
    assert (action.source, action.option_index, action.sub_index) == (70, 6, 0)
    hand(s, 80, "minion")
    assert p._dark_guardian_cost(s.entity(71), source, s)[0] == -4.5


def test_dark_guardian_preserves_real_key_hand_by_paying_mana_crystal_instead(setup):
    s, p, source = dark_guardian_cost_position(setup)
    s.entity(2).tags["RESOURCES"] = "7"
    for eid in range(80, 87):
        s.entities[eid] = Entity(eid, "YOG_516" if eid == 80 else "minion",
                                 tags={"ZONE": "HAND", "CONTROLLER": "1", "COST": "9" if eid == 80 else "2"})
    action = p.choose(s)
    assert (action.source, action.option_index, action.sub_index) == (70, 6, 1)
    assert "法力水晶" in action.reason


def test_dark_guardian_mana_penalty_accounts_for_next_known_curve_and_full_crystals(setup):
    s, p, source = dark_guardian_cost_position(setup)
    s.entity(2).tags["RESOURCES"] = "7"
    before = p._dark_guardian_cost(s.entity(72), source, s)[0]
    other = hand(s, 80, "minion", COST=8)
    assert p._dark_guardian_cost(s.entity(72), source, s)[0] == before - 2
    other.tags["COST"] = "2"
    s.entity(2).tags["RESOURCES"] = "10"
    assert p._dark_guardian_cost(s.entity(72), source, s)[0] > before
    p.choose(s)
    assert next(a for a in p.last_candidates if a.source == 70).sub_index == 1


@pytest.mark.parametrize("kind", ["play", "attack", "hero_power", "end_turn"])
def test_normal_actions_retain_actual_main_option_index(setup, kind):
    s, p = setup
    if kind == "play":
        hand(s, 30, "minion")
    elif kind == "attack":
        minion(s, 30, 1, 3, 3, [20])
    elif kind == "hero_power":
        s.entities[30] = Entity(30, "HERO_10bp", tags={"ZONE": "PLAY", "CONTROLLER": "1"})
        s.options.append(Option(2, "POWER", 30))
    s.options[-1].index = 17
    action = p.choose(s)
    assert action.kind == kind and action.option_index == 17


def test_discover_does_not_invent_a_main_option_index(setup):
    s, p = setup
    s.entities[30] = Entity(30, "minion", tags={"ZONE": "SETASIDE", "CONTROLLER": "1"})
    s.choices[8] = Choice(8, "me", "GENERAL", entities=[30])
    action = p.choose(s)
    assert action.kind == "choice" and action.option_index == -1
