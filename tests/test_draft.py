from dataclasses import asdict
import json

import pytest

from lushi.cards import Cards
from lushi.draft import DraftAdvisor


DATA = [
    {"id": "two", "name": "二费随从", "type": "MINION", "cost": 2, "attack": 2, "health": 3},
    {"id": "three", "name": "三费随从", "type": "MINION", "cost": 3, "attack": 3, "health": 4},
    {"id": "four", "name": "四费随从", "type": "MINION", "cost": 4, "attack": 4, "health": 5},
    {"id": "six", "name": "六费随从", "type": "MINION", "cost": 6, "attack": 6, "health": 7},
    {"id": "bad", "name": "虚弱随从", "type": "MINION", "cost": 4, "attack": 1, "health": 1},
    {"id": "premium", "name": "强大随从", "type": "MINION", "cost": 4, "attack": 4, "health": 5,
     "mechanics": ["RUSH", "DIVINE_SHIELD"]},
    {"id": "bolt", "name": "伤害法术", "type": "SPELL", "cost": 2, "text": "造成3点伤害。"},
    {"id": "aoe", "name": "清场法术", "type": "SPELL", "cost": 4, "text": "对所有敌方随从造成3点伤害。"},
    {"id": "draw", "name": "抽牌法术", "type": "SPELL", "cost": 2, "text": "抽两张牌。"},
    {"id": "beast", "name": "野兽随从", "type": "MINION", "cost": 2, "attack": 2, "health": 3, "races": ["BEAST"]},
    {"id": "beast_buff", "name": "野兽增益", "type": "MINION", "cost": 3, "attack": 3, "health": 4,
     "text": "战吼：使你的野兽获得+1/+1。"},
    {"id": "beast_discover", "name": "发现野兽", "type": "SPELL", "cost": 1, "text": "发现一张野兽牌。"},
    {"id": "unique", "name": "无重复传说", "type": "MINION", "cost": 4, "attack": 4, "health": 5,
     "text": "战吼：如果你的牌库里没有相同的牌，造成6点伤害。", "rarity": "LEGENDARY"},
    {"id": "reprint", "name": "无重复传说", "type": "MINION", "cost": 4, "attack": 4, "health": 5},
    {"id": "dormant", "name": "休眠随从", "type": "MINION", "cost": 2, "attack": 5, "health": 5, "text": "休眠两回合。"},
    {"id": "zero", "name": "零攻随从", "type": "MINION", "cost": 2, "attack": 0, "health": 5},
    {"id": "summon", "name": "召唤法术", "type": "SPELL", "cost": 2, "text": "召唤两个1/1的随从。"},
    {"id": "delayed", "name": "延迟召唤", "type": "SPELL", "cost": 1, "text": "在你的下个回合开始时，召唤一个3/3的随从。"},
]


@pytest.fixture
def advisor():
    return DraftAdvisor(Cards(data=DATA))


def test_compares_quality_within_mana_instead_of_largest_minion(advisor):
    result = advisor.choose(["six", "premium", "bad"])
    assert result.index == 1
    assert result.score == pytest.approx(sum(result.components.values()))
    assert json.loads(json.dumps(asdict(result)))["card_ids"] == ["premium"]


def test_complete_package_not_just_legendary_is_evaluated(advisor):
    result = advisor.choose([["premium", "bad", "bad", "bad"], ["four", "two", "three", "bolt"]])
    assert result.index == 1
    assert "完整4张" in result.reasons[0]


def test_package_members_count_as_guaranteed_synergy_and_order_is_irrelevant(advisor):
    ranks = advisor.rank([["beast_buff", "beast", "beast"], ["beast", "beast_buff", "beast"]])
    assert ranks[0].score == ranks[1].score
    assert ranks[0].components["synergy"] > 0
    assert advisor.rank(["beast_buff"])[0].components["synergy"] < 0


def test_only_real_early_board_cards_count_towards_curve(advisor):
    profile = advisor.profile(["two", "bolt", "draw", "dormant", "zero", "summon", "delayed"])
    assert profile["early_board"] == 2
    assert profile["removal"] == 1
    assert profile["resources"] == 1


def test_late_draft_repairs_missing_early_game(advisor):
    deck = ["three"] * 8 + ["four"] * 8 + ["six"] * 8
    result = advisor.choose(["premium", "two", "six"], deck)
    assert result.card_ids == ["two"]
    assert result.components["curve"] > 0
    assert any("补前期曲线" in reason for reason in result.reasons)


def test_a_deck_with_enough_early_cards_keeps_taking_quality(advisor):
    deck = ["two"] * 9 + ["three"] * 5 + ["four"] * 4
    result = advisor.choose(["two", "premium"], deck)
    assert result.card_ids == ["premium"]


def test_removal_and_draw_coverage_adjust_to_drafted_deck(advisor):
    missing = {r.card_ids[0]: r for r in advisor.rank(["aoe", "draw"], ["two"] * 20)}
    supplied = {r.card_ids[0]: r for r in advisor.rank(["aoe", "draw"], ["aoe"] * 10 + ["draw"] * 10)}
    assert missing["aoe"].components["coverage"] > supplied["aoe"].components["coverage"]
    assert missing["draw"].components["coverage"] > supplied["draw"].components["coverage"]


def test_does_not_invent_tribal_synergy_for_discovering_a_beast(advisor):
    assert advisor.rank(["beast_discover"], ["beast"] * 5)[0].components["synergy"] == 0
    assert advisor.rank(["beast"], ["two"] * 5)[0].components["synergy"] == 0


def test_duplicate_condition_accounts_for_current_candidate_and_reprints(advisor):
    clear = advisor.rank(["unique"], ["two", "three"])[0]
    repeated = advisor.rank(["unique"], ["reprint", "three"])[0]
    assert clear.components["constraints"] == 0
    assert repeated.components["constraints"] < 0


def test_never_autopicks_when_any_offer_is_incompletely_recognized(advisor):
    assert advisor.choose([["two", "missing"], ["premium"]]) is None
    assert advisor.choose(["two", []]) is None
    assert advisor.choose([]) is None
    ranks = advisor.rank(["missing", "two"])
    assert ranks[-1].unknown_ids == ["missing"]


def test_rarity_alone_does_not_raise_card_quality(advisor):
    common = {**DATA[0], "id": "common", "rarity": "COMMON"}
    legendary = {**DATA[0], "id": "legendary", "rarity": "LEGENDARY"}
    ranks = DraftAdvisor(Cards(data=[common, legendary])).rank(["common", "legendary"])
    assert ranks[0].score == ranks[1].score


def test_class_choice_explicitly_reports_implementation_preference(advisor):
    selected, reason = advisor.choose_class(["DEATHKNIGHT", "MAGE", "SHAMAN"])
    assert selected == "MAGE"
    assert "不是当前胜率榜" in reason
    assert advisor.choose_class([])[0] == ""


def test_start_of_game_vanishing_minion_is_not_a_two_mana_board_play():
    data = [
        {"id": "TIME_020", "name": "布洛克斯加", "type": "MINION", "cost": 2,
         "attack": 12, "health": 12, "mechanics": ["CHARGE", "START_OF_GAME_KEYWORD"],
         "text": "奇闻。冲锋。对战开始时：消失。击败全部4个来自阿古斯的恶魔以重新出现在手中。"},
        {"id": "ordinary", "name": "普通随从", "type": "MINION", "cost": 2, "attack": 2, "health": 3},
    ]
    advisor = DraftAdvisor(Cards(data=data))
    assert advisor.profile(["TIME_020"])["early_board"] == 0
    assert advisor.profile(["TIME_020"])["curve"] == {}
    assert advisor.choose(["TIME_020", "ordinary"]).card_ids == ["ordinary"]
    assert any("消失" in reason for reason in advisor.rank(["TIME_020"])[0].reasons)


def test_weapon_with_zero_durability_field_uses_printed_health_for_charges():
    card = {"id": "axe", "name": "塞纳留斯之斧", "type": "WEAPON", "cost": 3,
            "attack": 3, "durability": 0, "health": 2, "mechanics": ["LIFESTEAL"]}
    ordinary = {**card, "id": "ordinary", "durability": 2}
    advisor = DraftAdvisor(Cards(data=[card, ordinary]))
    ranks = advisor.rank(["axe", "ordinary"])
    assert ranks[0].score == ranks[1].score


def test_kill_trigger_is_not_a_second_hard_removal_effect():
    weapon = {"id": "axe", "name": "塞纳留斯之斧", "type": "WEAPON", "cost": 3,
              "attack": 3, "health": 2,
              "text": "吸血。在你的英雄攻击并消灭一个随从后，抽一张阿古斯传送门。"}
    features = DraftAdvisor.features(weapon)
    assert features.removal is False
    assert features.resources == pytest.approx(.65)
    destroy = {"id": "removal", "type": "SPELL", "cost": 3, "text": "消灭一个随从。"}
    assert DraftAdvisor.features(destroy).removal is True


def test_worm_eaten_python_pays_for_the_hand_card_it_shuffles_back():
    card = {"id": "BE_566", "name": "虫蛀缠蟒", "type": "MINION", "cost": 1,
            "attack": 3, "health": 3,
            "text": "战吼：选择一张你的手牌洗入你的牌库，其法力值消耗减少（1）点。"}
    vanilla = {**card, "id": "vanilla", "text": ""}
    advisor = DraftAdvisor(Cards(data=[card, vanilla]))
    actual, reasons = advisor._base(card)
    assert actual == advisor._base(vanilla)[0] - 10
    assert any("洗回牌库" in reason for reason in reasons)


def test_quantum_destabilizer_is_not_valued_as_an_unconditional_four_nine():
    card = {"id": "TIME_060", "type": "MINION", "cost": 3, "attack": 4, "health": 9,
            "text": "本随从受到的所有伤害翻倍。"}
    vanilla = {**card, "id": "vanilla", "text": ""}
    advisor = DraftAdvisor(Cards(data=[card, vanilla]))
    score, reasons = advisor._base(card)
    assert score < advisor._base(vanilla)[0] - 10
    assert any("等效生命" in reason for reason in reasons)


def test_coconut_cannoneer_has_a_future_single_target_trigger_not_immediate_aoe():
    card = {"id": "VAC_532", "type": "MINION", "cost": 2, "attack": 1, "health": 4,
            "text": "在相邻的随从攻击后，随机对一个敌人造成1点伤害。"}
    features = DraftAdvisor.features(card)
    assert features.triggered_removal is True
    assert features.removal is False and features.aoe is False
    advisor = DraftAdvisor(Cards(data=[card]))
    assert advisor.profile(["VAC_532"])["aoe"] == 0
    assert advisor.profile(["VAC_532"])["removal"] == 0
    assert any("需未来触发" in reason for reason in advisor.rank(["VAC_532"])[0].reasons)


def test_delayed_and_outcast_draw_are_discounted_per_effect_not_per_whole_card():
    delayed = {"id": "YOG_401", "type": "SPELL", "cost": 3, "text": "在你的下个回合开始时，额外抽三张牌。"}
    outcast = {"id": "CORE_BT_480", "type": "MINION", "cost": 1, "attack": 1, "health": 1,
               "text": "流放：抽一张牌。"}
    mixed = {"id": "CORE_BT_491", "type": "SPELL", "cost": 2, "text": "抽一张牌。流放：再抽一张。"}
    assert DraftAdvisor.features(delayed).resources == pytest.approx(3 * .65)
    assert DraftAdvisor.features(outcast).resources == pytest.approx(.65)
    assert DraftAdvisor.features(mixed).resources == pytest.approx(1 + .65)


def test_unconditional_draw_does_not_become_conditional_because_later_effect_is():
    card = {"id": "mixed", "type": "SPELL", "cost": 2,
            "text": "抽一张牌。如果你控制一个野兽，则使其获得+1/+1。"}
    assert DraftAdvisor.features(card).resources == 1


def test_oasis_outlaws_discover_reference_does_not_create_a_second_card():
    card = {"id": "WW_404", "type": "SPELL", "cost": 1,
            "text": "发现一张纳迦牌。如果你在本牌在你手中时使用过纳迦牌，发现的牌法力值消耗减少（1）点。"}
    assert DraftAdvisor.features(card).resources == 1


def test_coil_carrier_topdeck_discover_is_not_an_extra_card_in_hand():
    card = {"id": "BE_150", "name": "线圈携载机", "type": "MINION", "cost": 2,
            "attack": 3, "health": 2,
            "text": "战吼：发现一张法术牌并置于你的牌库顶，其法力值消耗减少（2）点。"}
    advisor = DraftAdvisor(Cards(data=[card]))
    assert advisor.features(card).resources == 0
    assert advisor.profile(["BE_150"])["resources"] == 0
    assert any("后续抽牌" in reason for reason in advisor.rank(["BE_150"])[0].reasons)


def test_dark_iron_herald_delayed_symmetric_deathrattle_is_not_immediate_aoe():
    card = {"id": "TIME_EVENT_300", "name": "黑铁先驱", "type": "MINION", "cost": 4,
            "attack": 7, "health": 4, "mechanics": ["DEATHRATTLE"],
            "text": "亡语：召唤一个0/7的末日预言者。末日预言者会在你的回合开始时消灭所有随从。"}
    advisor = DraftAdvisor(Cards(data=[card]))
    feature = advisor.features(card)
    assert not feature.removal and not feature.aoe and not feature.triggered_removal
    assert advisor.profile([card["id"]])["aoe"] == 0
    assert any("对称清场" in reason for reason in advisor.rank([card["id"]])[0].reasons)


def test_servant_draw_condition_is_not_assumed_with_fewer_than_five_drafted_spells():
    card = {"id": "YOG_518", "name": "多事的仆从", "type": "MINION", "cost": 3,
            "attack": 3, "health": 4,
            "text": "战吼：在本局对战中，如果你施放过5个或以上法术，抽两张牌。"}
    advisor = DraftAdvisor(Cards(data=DATA + [card]))
    without_spells = advisor.rank(["YOG_518"], ["three"] * 15)[0]
    with_four = advisor.rank(["YOG_518"], ["bolt"] * 4 + ["three"] * 11)[0]
    with_five = advisor.rank(["YOG_518"], ["bolt"] * 5 + ["three"] * 10)[0]
    assert without_spells.components["constraints"] < 0
    assert with_four.components["constraints"] == without_spells.components["constraints"]
    assert with_five.components["constraints"] == 0
    assert advisor.profile(["YOG_518", "three"])["resources"] == 0
    assert advisor.profile(["YOG_518"] + ["bolt"] * 5)["resources"] == 1


def test_kraken_friendly_sacrifice_does_not_count_as_enemy_removal():
    card = {"id": "TTN_754", "name": "饥饿的海怪", "type": "MINION", "cost": 3,
            "attack": 2, "health": 5, "mechanics": ["BATTLECRY", "DEATHRATTLE"],
            "text": "战吼：消灭一个友方随从。亡语：召唤一个被消灭随从的复制。"}
    advisor = DraftAdvisor(Cards(data=[card]))
    assert not advisor.features(card).removal
    assert advisor.profile(["TTN_754"])["removal"] == 0
    assert advisor.rank(["TTN_754"])[0].components["base"] == 51
    assert any("友方" in reason for reason in advisor.rank(["TTN_754"])[0].reasons)


@pytest.mark.parametrize("card", [
    {"id": "TTN_927", "type": "MINION", "cost": 3, "attack": 3, "health": 4,
     "text": "战吼：将一个友方树人变形成为5/5并具有嘲讽的古树。"},
    {"id": "TIME_EVENT_301", "type": "MINION", "cost": 8, "attack": 8, "health": 8,
     "text": "战吼：随机消灭一个其他随从。你手牌中每有一张龙牌，重复一次。"},
])
def test_friendly_transform_and_random_symmetric_destroy_are_not_enemy_removal(card):
    advisor = DraftAdvisor(Cards(data=[card]))
    assert not advisor.features(card).removal
    assert advisor.profile([card["id"]])["removal"] == 0


def test_three_five_cost_package_members_count_toward_later_five_cost_congestion():
    eye = {"id": "YOG_515", "name": "混沌之眼", "type": "MINION", "cost": 5,
           "attack": 5, "health": 4, "text": "战吼：获取两张1/1的混乱触须。"}
    advisor = DraftAdvisor(Cards(data=DATA + [eye]))
    sparse = advisor.rank(["YOG_515"], ["two"] * 14)[0]
    crowded = advisor.rank(["YOG_515"], ["YOG_515"] * 3 + ["two"] * 11)[0]
    assert crowded.components["curve"] < 0 < sparse.components["curve"]
    assert any("五费" in reason for reason in crowded.reasons)
