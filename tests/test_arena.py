"""Arena UI decisions with synthetic OCR and a driver that records inputs only."""
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from lushi.arena import ArenaController, CardNameResolver
from lushi.cards import Cards
from lushi.draft import DraftScore
from lushi.vision import Scene, TextBox, Vision


CARD_DATA = [
    {"id": "legend0", "name": "布洛克斯加", "type": "MINION", "collectible": True,
     "dbfId": 100, "cost": 2, "attack": 12, "health": 12},
    {"id": "skin", "name": "布洛克斯加", "type": "HERO", "collectible": True, "dbfId": 900},
    {"id": "legend1", "name": "传奇猎手", "type": "MINION", "collectible": True,
     "dbfId": 101, "cost": 4, "attack": 4, "health": 5},
    {"id": "legend2", "name": "传奇卫士", "type": "MINION", "collectible": True,
     "dbfId": 102, "cost": 5, "attack": 5, "health": 6},
    {"id": "support", "name": "可靠士兵", "type": "MINION", "collectible": True,
     "dbfId": 103, "cost": 2, "attack": 2, "health": 3},
    {"id": "spell", "name": "火焰冲击术", "type": "SPELL", "collectible": True,
     "dbfId": 104, "cost": 2, "text": "造成3点伤害。"},
    {"id": "token", "name": "可靠士兵", "type": "MINION", "collectible": False,
     "dbfId": 999, "cost": 1, "attack": 1, "health": 1},
    {"id": "TIME_020t1", "name": "塞纳留斯之斧", "type": "WEAPON",
     "dbfId": 120082, "cost": 3, "attack": 3, "health": 2},
    {"id": "TIME_020t2", "name": "第一道阿古斯传送门", "type": "SPELL",
     "dbfId": 120083, "cost": 0},
]


def box(text, x=.5, y=.5, score=.99):
    return TextBox(text, score, x, y)


def restart_controller(controller):
    controller.close()
    restored = ArenaController(engine=controller.engine)
    controller._restarted.append(restored)
    return restored


def test_short_rules_need_complete_multiple_keywords_and_unique_near_title():
    card = {"id": "TIME_056", "name": "青铜雏龙", "type": "MINION", "collectible": True,
            "cost": 3, "attack": 4, "health": 1, "text": "<b>吸血</b>。<b>圣盾</b>"}
    resolver = CardNameResolver(Cards(data=[card]))
    assert resolver.resolve("青铜维龙") is None  # General name threshold is unchanged.
    assert resolver.resolve_keyword_rules("青铜维龙", "吸血。圣盾")["id"] == "TIME_056"
    for name, rules in [("雏龙", "吸血圣盾"), ("蓝色士兵", "吸血圣盾"),
                        ("青铜维龙", "吸血"), ("青铜维龙", "吸血圣盾嘲讽")]:
        assert resolver.resolve_keyword_rules(name, rules) is None
    rival = dict(card, id="rival", name="青铜幼龙")
    assert CardNameResolver(Cards(data=[card, rival])).resolve_keyword_rules("青铜维龙", "吸血圣盾") is None
    longer = dict(card, text="吸血。圣盾。战吼：抽一张牌。")
    assert CardNameResolver(Cards(data=[longer])).resolve_keyword_rules("青铜维龙", "吸血圣盾") is None


def test_near_short_title_requires_all_printed_stats_complete_rules_and_uniqueness():
    card = {"id": "BE_193", "name": "膨水鳐", "type": "MINION", "collectible": True,
            "cost": 1, "attack": 1, "health": 2, "text": "<b>剧毒</b>"}
    stats = dict(cost=1, attack=1, health=2)
    resolver = CardNameResolver(Cards(data=[card]))
    assert resolver.resolve("膨水蟹") is None
    assert resolver.resolve_printed_stats("膨水蟹", "剧毒", stats)["id"] == "BE_193"
    for bad in ({}, dict(cost=1, attack=1), dict(stats, health=3), dict(stats, cost="1")):
        assert resolver.resolve_printed_stats("膨水蟹", "剧毒", bad) is None
    assert resolver.resolve_printed_stats("膨水蟹", "", stats) is None
    assert resolver.resolve_printed_stats("蓝色虾", "剧毒", stats) is None
    rival = dict(card, id="rival", name="膨水虾")
    assert CardNameResolver(Cards(data=[card, rival])).resolve_printed_stats("膨水蟹", "剧毒", stats) is None
    longer = dict(card, text="剧毒。战吼：抽一张牌。")
    assert CardNameResolver(Cards(data=[longer])).resolve_printed_stats("膨水蟹", "剧毒", stats) is None


def mana_gem_frame(count):
    """Synthetic RGB fixture; never captures or edits a real game screen."""
    frame = Image.new("RGB", (1000, 1000))
    draw = ImageDraw.Draw(frame)
    for y in (.303, .349, .396)[:count]:
        draw.rectangle((432, round(y * 1000) - 8, 444, round(y * 1000) + 8), fill=(20, 40, 230))
    return frame


class RecordingDriver:
    def __init__(self):
        self.clicks = []
        self.moves = []

    def click(self, point):
        self.clicks.append(point)

    def move(self, point):
        self.moves.append(point)


@pytest.fixture
def controller(tmp_path, monkeypatch):
    monkeypatch.setattr("lushi.arena.DATA", tmp_path)
    events, statuses, reads = [], [], []
    engine = SimpleNamespace(
        cards=Cards(data=CARD_DATA),
        config=SimpleNamespace(max_games=1, arena_entries=1, install_dir=str(tmp_path)),
        stats={"games": 0}, driver=RecordingDriver(), stop_event=Event(),
        pause=lambda duration: None, last_progress=0, awaiting_match=False, navigation_tries=0,
        last_frame=mana_gem_frame(3),
        vision=SimpleNamespace(read_region=lambda *args, **kwargs: Scene([])),
        status=lambda *args: statuses.append(args),
        emit=lambda kind, **kwargs: events.append({"kind": kind, **kwargs}),
        read_scene=lambda save=False: reads.append(save) or Scene([]),
        events=events, statuses=statuses, reads=reads,
    )
    result = ArenaController(engine)
    result._restarted = []
    yield result
    result.close()
    for restored in result._restarted:
        restored.close()


def entry_scene(tickets="31张通票"):
    return Scene([box("选择英雄，构筑套牌，赢取最佳奖励", .4, .25),
                  box("最佳奖励", .75, .24), box(tickets, .78, .84),
                  box("使用通票", .78, .9)])


def draft_scene():
    return Scene([box("选择一张卡牌", .45, .1), box("可靠士兵", .28, .4),
                  box("火焰冲击术", .42, .4), box("传奇卫士", .55, .4),
                  box("5/30", .78, .5)])


def test_entry_instructions_containing_select_hero_are_not_the_hero_screen():
    assert entry_scene().kind == "arena_entry"
    hero = Scene([box("选择你的英雄", .45, .1), box("法师", .28, .45),
                  box("恶魔猎手", .42, .45), box("战士", .55, .45)])
    assert hero.kind == "arena_heroes"


def test_fading_entry_instructions_are_not_a_draft_heading():
    scene = Scene([box("选择英雄，从我们提供的卡牌中选牌构筑套牌！", .4, .82)])
    assert scene.kind == "unknown"


def test_completed_run_reward_chest_is_classified():
    assert Scene([box("本轮游戏完成！", .5, .2)]).kind == "arena_rewards"


def test_reward_detector_requires_large_cyan_tokens_and_ignores_footer():
    frame = Image.new("RGB", (1000, 600), (10, 60, 60))
    draw = ImageDraw.Draw(frame)
    draw.rectangle((250, 230, 390, 370), fill=(10, 220, 225))
    draw.rectangle((600, 230, 740, 370), fill=(10, 220, 225))
    draw.rectangle((450, 520, 600, 595), fill=(10, 220, 225))
    points = ArenaController.reward_tokens(frame)
    assert len(points) == 2
    assert points[0] == pytest.approx((.32, .5), abs=.01)
    assert points[1] == pytest.approx((.67, .5), abs=.01)


def completed_arena():
    return SimpleNamespace(complete=True, game_type="GT_ARENA")


def open_rewards(controller):
    assert controller.tick(Scene([box("本轮游戏完成！", .5, .2)]), completed_arena())
    assert controller.reward_opened


def test_reward_detector_excludes_glowing_entry_button_below_reward_row():
    frame = Image.new("RGB", (1000, 600), (10, 60, 60))
    # This large cyan shape passed the previous visual token detector and was
    # the ticket entry button after the reward overlay faded away.
    ImageDraw.Draw(frame).rectangle((670, 330, 810, 470), fill=(10, 220, 225))
    assert ArenaController.reward_tokens(frame) == []


def test_unknown_scene_without_opened_chest_never_detects_or_clicks_rewards(controller, monkeypatch):
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: pytest.fail("unauthorized CV"))
    controller.reward_revealed = [(.32, .5)]  # Old volatile state grants no permission.
    assert controller.tick(Scene([box("领取", .5, .82)]), completed_arena()) is False
    assert controller.engine.driver.clicks == []


def test_reward_targets_are_fixed_and_each_is_attempted_once_even_after_restart(controller, monkeypatch):
    open_rewards(controller)
    calls = []
    def initial_points(frame):
        calls.append(frame)
        return [(.32, .5), (.67, .5)]
    monkeypatch.setattr(controller, "reward_tokens", initial_points)
    assert controller.tick(Scene([]), completed_arena())
    assert len(calls) == 1
    assert controller.engine.driver.clicks == [(.49, .52), (.32, .5)]

    restored = restart_controller(controller)
    assert restored.reward_opened
    assert restored.reward_targets == [(.32, .5), (.67, .5)]
    assert restored.reward_revealed == [(.32, .5)]
    monkeypatch.setattr(restored, "reward_tokens", lambda frame: pytest.fail("must not acquire new targets"))
    assert restored.tick(Scene([]), completed_arena())
    assert restored.tick(Scene([]), completed_arena()) is False
    assert restored.tick(Scene([box("本轮游戏完成！", .5, .2)]), completed_arena()) is False
    assert controller.engine.driver.clicks == [(.49, .52), (.32, .5), (.67, .5)]


@pytest.mark.parametrize("points", [[(.75, .67)], [(.32, .5)],
                                    [(.32, .5), (.75, .67)],
                                    [(.32, .5), (.33, .5)],
                                    [(.2+i*.11, .5) for i in range(6)]])
def test_reward_first_detection_requires_two_to_five_distinct_safe_centers(controller, monkeypatch, points):
    open_rewards(controller)
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: points)
    assert controller.tick(Scene([]), completed_arena())
    assert controller.reward_targets == []
    assert controller.engine.driver.clicks == [(.49, .52)]


def test_reward_attempt_is_persisted_before_click_even_when_input_fails(controller, monkeypatch):
    open_rewards(controller)
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: [(.32, .5), (.67, .5)])
    monkeypatch.setattr(controller.engine.driver, "click", lambda point: (_ for _ in ()).throw(RuntimeError("input stopped")))
    with pytest.raises(RuntimeError, match="input stopped"):
        controller.tick(Scene([]), completed_arena())
    restored = restart_controller(controller)
    assert restored.reward_revealed == [(.32, .5)]


@pytest.mark.parametrize("x, clicked", [(.35, True), (.5, True), (.65, True), (.7, False), (.78, False), (.2, False)])
def test_reward_claim_button_must_be_central(controller, x, clicked):
    open_rewards(controller)
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = list(controller.reward_targets)
    handled = controller.tick(Scene([box("领取", x, .82)]), completed_arena())
    assert handled is clicked
    assert controller.engine.driver.clicks == ([(.49, .52), (x, .82)] if clicked else [(.49, .52)])


def test_live_two_reward_layout_finishes_at_middle_button_after_restore(controller, monkeypatch):
    # Actual OCR from session-20261116-001841-error.png, not a guessed slot.
    done = TextBox("完成", 0.9977126121520996, .486328125, .45875,
                   .044270833333333336, .045)
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = list(controller.reward_targets)
    controller.save()
    restored = restart_controller(controller)
    monkeypatch.setattr(restored, "reward_tokens", lambda frame: pytest.fail("no further CV after rewards"))
    assert restored.tick(Scene([box("轰炸", .28, .3), done, box("火焰", .28, .7)]), completed_arena())
    assert controller.engine.driver.clicks == [(.486328125, .45875)]


@pytest.mark.parametrize("text,x,y,score", [
    ("完成", .78, .46, .99), ("完成", .2, .46, .99),
    ("完成", .5, .25, .99), ("完成", .5, .70, .99),
    ("完成", .5, .46, .89), ("领取", .5, .46, .99), ("完成任务", .5, .46, .99),
])
def test_middle_reward_completion_rejects_side_low_confidence_or_partial_text(controller, text, x, y, score):
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = list(controller.reward_targets)
    assert controller.tick(Scene([box(text, x, y, score)]), completed_arena()) is False
    assert controller.engine.driver.clicks == []


def test_middle_completion_does_not_authorize_unopened_rewards(controller, monkeypatch):
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = list(controller.reward_targets)
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: pytest.fail("unauthorized CV"))
    assert controller.tick(Scene([box("完成", .486, .459)]), completed_arena()) is False
    assert controller.engine.driver.clicks == []


def test_middle_completion_waits_until_each_fixed_reward_was_revealed(controller):
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = [(.32, .5)]
    assert controller.tick(Scene([box("完成", .486, .459)]), completed_arena())
    assert controller.engine.driver.clicks == [(.67, .5)]


def test_ambiguous_middle_completion_labels_are_not_clicked(controller):
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = list(controller.reward_targets)
    assert controller.tick(Scene([box("完成", .45, .46), box("完成", .55, .46)]), completed_arena()) is False
    assert controller.engine.driver.clicks == []


def test_reward_fade_to_unknown_then_zero_budget_entry_cannot_spend_ticket(controller, monkeypatch):
    controller.engine.config.arena_entries = 0
    open_rewards(controller)
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: [(.32, .5), (.67, .5)])
    controller.tick(Scene([]), completed_arena())
    controller.tick(Scene([]), completed_arena())
    monkeypatch.setattr(controller, "reward_tokens", lambda frame: pytest.fail("CV after all rewards"))
    fading_entry = Scene([box("选择英雄，从我们提供的卡牌中选牌构筑套牌！", .4, .82),
                          box("领取", .78, .8)])
    assert fading_entry.kind == "unknown"
    assert controller.tick(fading_entry, completed_arena()) is False
    assert controller.tick(entry_scene(), completed_arena())
    assert controller.engine.stop_event.is_set()
    assert controller.entries == 0
    assert not controller.reward_opened
    assert not controller.reward_targets
    assert not controller.reward_revealed
    assert controller.engine.driver.clicks == [(.49, .52), (.32, .5), (.67, .5)]
    assert not restart_controller(controller).reward_opened


@pytest.mark.parametrize("kind", ["arena_entry", "arena_heroes", "arena_draft", "arena_ready", "hub"])
def test_recognized_nonreward_phase_clears_reward_permission_before_other_work(controller, monkeypatch, kind):
    controller.reward_opened = True
    controller.reward_targets = [(.32, .5), (.67, .5)]
    controller.reward_revealed = [(.32, .5)]
    controller.engine.stats["games"] = 1
    monkeypatch.setattr(controller, "draft_tick", lambda scene: None)
    scene = (Scene([box("选择你的英雄", .45, .1), box("德鲁伊", .28, .45),
                    box("恶魔猎手", .42, .45), box("战士", .55, .45)]) if kind == "arena_heroes"
             else SimpleNamespace(kind=kind, find=lambda *args, **kwargs: None, boxes=[]))
    assert controller.tick(scene, completed_arena())
    assert not controller.reward_opened
    assert controller.reward_targets == controller.reward_revealed == []
    assert not restart_controller(controller).reward_opened


def test_new_hero_screen_clears_old_thirty_card_deck_and_uncommitted_pick(controller, monkeypatch):
    controller.data.update(deck=["support"]*30, hero_class="MAGE",
                           pending={"cards": ["spell"]*4, "fingerprint": "previous"})
    controller.last_fingerprint = "previous"
    scene = Scene([box("选择你的英雄", .45, .1), box("德鲁伊", .28, .45),
                   box("恶魔猎手", .42, .45), box("战士", .55, .45), box("选择", .5, .8)])
    monkeypatch.setattr(controller.advisor, "choose_class", lambda choices: ("DRUID", "test"))
    assert controller.tick(scene, None)
    assert controller.data["deck"] == []
    assert controller.data["pending"] is None
    assert controller.data["hero_class"] == "DRUID"
    assert controller.last_fingerprint == ""
    assert controller.engine.driver.clicks == [(.28, .33)]
    restored = restart_controller(controller)
    assert restored.data["deck"] == []
    assert restored.data["pending"] is None


def test_picked_hero_confirmation_preserves_identity_even_with_hero_heading(controller, monkeypatch):
    offers = Scene([box("选择你的英雄", .45, .1), box("德鲁伊", .28, .45),
                    box("恶魔猎手", .42, .45), box("战士", .55, .45)])
    monkeypatch.setattr(controller.advisor, "choose_class", lambda choices: ("DRUID", "test"))
    assert controller.tick(offers, None)
    restored = restart_controller(controller)
    preview = Scene([box("选择你的英雄", .45, .1), box("德鲁伊", .42, .45),
                     box("英雄技能", .5, .6), box("选择", .5, .8)])
    assert preview.kind == "arena_heroes"
    assert restored.tick(preview, None)
    assert restored.data["hero_class"] == "DRUID"
    assert restored.data["hero_pending"] is True
    assert restored.engine.driver.clicks == [(.28, .33), (.5, .8)]
    restored.tick(draft_scene(), None)
    assert restored.data["hero_class"] == "DRUID"
    assert restored.data["hero_pending"] is False


@pytest.mark.parametrize("hero, picked, skill", [("MAGE", False, True), ("INVALID", True, True),
                                                 ("MAGE", True, False)])
def test_old_card_pending_cannot_authorize_an_unverified_hero_confirmation(controller, hero, picked, skill):
    controller.data.update(hero_class=hero, hero_pending=picked, deck=["support"]*30,
                           pending={"cards": ["spell"], "fingerprint": "old-card"})
    texts = [box("选择你的英雄", .45, .1), box("法师", .42, .45), box("选择", .5, .8)]
    if skill:
        texts.append(box("英雄技能", .5, .6))
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(Scene(texts), None)
    assert controller.engine.driver.clicks == []
    assert controller.data["deck"] == ["support"]*30


@pytest.mark.parametrize("data", [CARD_DATA, list(reversed(CARD_DATA))])
def test_same_named_collectible_hero_skin_cannot_replace_the_draft_minion(data):
    resolver = CardNameResolver(Cards(data=data))
    assert resolver.resolve("布洛克斯加")["id"] == "legend0"
    assert resolver.resolve("可靠士兵")["id"] == "support"


def test_fabled_package_support_cards_without_collectible_flag_are_recognized():
    resolver = CardNameResolver(Cards(data=CARD_DATA))
    assert resolver.resolve("塞纳留斯之斧")["id"] == "TIME_020t1"
    assert resolver.resolve("第一道阿古斯传送门")["id"] == "TIME_020t2"


def test_resolver_uses_full_correct_rules_to_recover_a_misread_card_title():
    cards = Cards(data=[
        {"id": "oasis", "name": "绿洲歹徒", "collectible": True, "type": "SPELL",
         "text": "发现一张纳迦牌。如果你在本牌在你手中时使用过纳迦牌，发现的牌法力值消耗减少（1）点。"},
        {"id": "guard", "name": "怒刺蛮兵", "collectible": True, "type": "MINION",
         "text": "嘲讽。在本随从被攻击后，对所有敌人造成1点伤害。"},
    ])
    resolver = CardNameResolver(cards)
    assert resolver.resolve("绿洲罗徒") is None
    assert resolver.resolve_rules("绿洲罗徒", cards.get("oasis")["text"])["id"] == "oasis"
    assert resolver.resolve_rules("怒刺变兵", cards.get("guard")["text"])["id"] == "guard"


def test_resolver_rejects_wrong_or_incomplete_rules_despite_similar_title():
    card = {"id": "oasis", "name": "绿洲歹徒", "collectible": True, "type": "SPELL",
            "text": "发现一张纳迦牌。如果你在本牌在你手中时使用过纳迦牌，发现的牌法力值消耗减少（1）点。"}
    resolver = CardNameResolver(Cards(data=[card]))
    assert resolver.resolve_rules("绿洲罗徒", "战吼：随机消灭所有敌方随从，并抽三张牌。") is None
    assert resolver.resolve_rules("绿洲罗徒", "战吼：") is None


def test_resolver_rejects_two_similarly_named_cards_with_matching_rules():
    rules = "战吼：抽一张牌，使其法力值消耗减少（1）点。"
    cards = Cards(data=[
        {"id": "first", "name": "绿洲歹徒", "collectible": True, "type": "MINION", "text": rules},
        {"id": "second", "name": "绿洲暴徒", "collectible": True, "type": "MINION", "text": rules},
    ])
    assert CardNameResolver(cards).resolve_rules("绿洲罗徒", rules) is None


@pytest.mark.parametrize("tickets", ["0张通票", "0通票", "通票", "无法识别"])
def test_zero_or_unreadable_ticket_count_never_clicks_entry(controller, tickets):
    with pytest.raises(RuntimeError, match="通票"):
        controller.tick(entry_scene(tickets), None)
    assert controller.engine.driver.clicks == []
    assert controller.entries == 0
    assert controller.entry_pending is False


def test_zero_entry_budget_stops_at_new_entry_without_spending(controller):
    controller.engine.config.arena_entries = 0
    assert controller.tick(entry_scene(), None) is True
    assert controller.engine.stop_event.is_set()
    assert controller.engine.driver.clicks == []
    assert controller.entries == 0
    phase, message = controller.engine.statuses[-1]
    assert phase == "已停止"
    assert "通票上限为 0" in message and "上限设为 1" in message


def test_zero_entry_budget_continues_existing_draft(controller):
    e = controller.engine
    e.config.arena_entries = 0
    controller.data.update(hero_class="MAGE", deck=["support"])
    assert controller.tick(draft_scene(), None) is True
    assert not e.stop_event.is_set()
    assert len(e.driver.clicks) == 1
    assert controller.data["deck"] == ["support"]
    assert controller.data["pending"]["cards"]
    assert controller.entries == 0


def interrupted_single_pick(controller):
    scene = draft_scene()
    controller.data.update(hero_class="MAGE", deck=["support"] * 5)
    controller.tick(scene, None)
    saved = controller.data["pending"]["cards"][:]
    target = controller.engine.driver.clicks.pop()
    restored = restart_controller(controller)
    return restored, scene, saved, target


def test_continue_rechecks_old_offer_then_commits_once(controller):
    restored, scene, picked, target = interrupted_single_pick(controller)
    restored.engine.read_scene = lambda **kw: scene
    restored.tick(scene, None)
    restored.tick(scene, None)
    assert restored.engine.driver.clicks == [target]
    assert len(restored.data["deck"]) == 5
    scene.boxes[-1].text = "6/30"
    restored.tick(scene, None)
    assert restored.data["deck"] == ["support"] * 5 + picked
    assert restored.data["pending"] is None and restored.engine.driver.clicks == [target]
    assert restored.entries == 0


def test_continue_rejects_changed_offers_even_on_second_frame(controller):
    restored, scene, _, _ = interrupted_single_pick(controller)
    changed = draft_scene()
    changed.boxes[1].text, changed.boxes[2].text = changed.boxes[2].text, changed.boxes[1].text
    restored.engine.read_scene = lambda **kw: changed
    with pytest.raises(RuntimeError, match="三个候选"):
        restored.tick(scene, None)
    assert not restored.engine.driver.clicks and restored.data["pending"]


def test_late_count_update_between_reads_does_not_replay(controller):
    restored, scene, picked, _ = interrupted_single_pick(controller)
    advanced = draft_scene()
    advanced.boxes[-1].text = "6/30"
    restored.engine.read_scene = lambda **kw: advanced
    restored.tick(scene, None)
    restored.tick(advanced, None)
    assert restored.data["deck"][-1:] == picked
    assert not restored.engine.driver.clicks and restored.data["pending"] is None


def test_unconfirmed_retry_stops_after_one_click(controller):
    restored, scene, _, target = interrupted_single_pick(controller)
    restored.engine.read_scene = lambda **kw: scene
    restored.tick(scene, None)
    restored.waiting_at -= 16
    with pytest.raises(RuntimeError, match="已保留当前选牌进度"):
        restored.tick(scene, None)
    assert restored.engine.driver.clicks == [target]
    assert len(restored.data["deck"]) == 5


@pytest.mark.parametrize("labels", [[], [("5/30", .65)], [("5/30", .99), ("6/30", .99)]])
def test_continue_waits_when_count_cannot_be_verified(controller, labels):
    restored, scene, _, _ = interrupted_single_pick(controller)
    scene.boxes.pop()
    scene.boxes.extend(box(label, .78, .5, confidence) for label, confidence in labels)
    restored.tick(scene, None)
    assert not restored.engine.driver.clicks and restored.data["pending"]
    assert len(restored.data["deck"]) == 5


def test_zero_entry_budget_still_starts_a_previously_drafted_run(controller):
    e = controller.engine
    e.config.arena_entries = 0
    controller.data.update(hero_class="MAGE", deck=["support"] * 30)
    scene = Scene([box("竞技模式", .407, .026), box("最佳奖励", .414, .327),
                   box("28张通票", .747, .464), box("当前游戏", .406, .688),
                   box("开始", .753, .765), box("查看套牌", .519, .874)])
    assert scene.kind == "arena_ready"
    assert controller.tick(scene, None) is True
    assert not e.stop_event.is_set()
    assert e.awaiting_match
    assert e.driver.clicks == [(.753, .765)]
    assert controller.entries == 0


def test_ready_rechecks_new_start_button_after_undelivered_move(controller, monkeypatch):
    from lushi.driver import CursorNotSettled
    e = controller.engine
    attempted = []
    def click(point):
        attempted.append(point)
        if len(attempted) == 1:
            raise CursorNotSettled("鼠标停在原位")
    monkeypatch.setattr(e.driver, "click", click)
    def ready(x):
        return Scene([box("做好准备", .4, .1), box("开始", x, .78)])
    assert controller.tick(ready(.74), None)
    assert not e.awaiting_match and not e.stop_event.is_set()
    assert e.statuses[-1][0] == "等待鼠标"
    assert controller.tick(ready(.76), None)
    assert e.awaiting_match and attempted == [(.74, .78), (.76, .78)]
    assert not e.driver.moves and controller.entries == 0


def test_ready_reports_persistent_input_failure_with_box_visible(controller, monkeypatch):
    from lushi.driver import CursorNotSettled
    e = controller.engine
    attempted = []
    def click(point):
        attempted.append(point)
        raise CursorNotSettled("鼠标停在原位")
    monkeypatch.setattr(e.driver, "click", click)
    scene = Scene([box("做好准备", .4, .1), box("开始", .75, .78), box("切换外置", .11, .14)])
    assert controller.tick(scene, None)
    assert controller.tick(scene, None)
    with pytest.raises(RuntimeError, match="三次尝试均未点击.*切换外置"):
        controller.tick(scene, None)
    assert attempted == [(.75, .78)] * 3
    assert not e.awaiting_match and controller.entries == 0


def test_entry_with_start_text_still_checks_the_ticket_budget(controller):
    controller.engine.config.arena_entries = 0
    scene = entry_scene()
    scene.boxes.extend([box("竞技模式", .407, .026), box("开始", .753, .765)])
    assert scene.kind == "arena_entry"
    assert controller.tick(scene, None)
    assert controller.engine.stop_event.is_set()
    assert controller.engine.driver.clicks == []


def test_arena_leaves_constructed_deck_screen_instead_of_starting_standard(controller):
    scene = Scene([box("选择套牌", .4, .1), box("开始", .75, .8), box("返回", .82, .94)])
    assert scene.kind == "decks"
    assert controller.tick(scene, None)
    assert controller.engine.driver.clicks == [(.82, .94)]
    assert not controller.engine.awaiting_match


@pytest.mark.parametrize("scene", [
    Scene([box("选择套牌", .4, .1), box("开始", .75, .8)]),
    Scene([box("选择模式", .4, .1), box("标准模式", .5, .5)]),
])
def test_arena_never_falls_through_to_constructed_matching(controller, scene):
    with pytest.raises(RuntimeError, match="主菜单"):
        controller.tick(scene, None)
    assert controller.engine.driver.clicks == []


def test_missing_arena_hub_entry_never_falls_through_to_traditional_play(controller):
    scene = Scene([box("传统对战", .5, .3), box("酒馆战棋", .5, .4)])
    assert scene.kind == "hub"
    with pytest.raises(RuntimeError, match="竞技场入口"):
        controller.tick(scene, None)
    assert controller.engine.driver.clicks == []


def test_unchanged_hub_stops_retrying_arena_entry(controller):
    scene = Scene([box("传统对战", .5, .3), box("酒馆战棋", .5, .4),
                   box("地上竞技场模式环境", .06, .2), box("竞技模式", .5, .45)])
    for _ in range(3):
        assert controller.tick(scene, None)
    with pytest.raises(RuntimeError, match="3 次后仍未确认页面跳转"):
        controller.tick(scene, None)
    assert controller.engine.driver.clicks == [(.5, .45)] * 3
    assert controller.entries == 0


def test_unrecognized_third_offer_does_not_pick_from_two_known_cards(controller):
    scene = draft_scene()
    scene.boxes[3].text = "无法识别的卡牌"
    with pytest.raises(RuntimeError, match="完整候选"):
        controller.tick(scene, None)
    assert controller.engine.driver.clicks == []
    assert controller.data["pending"] is None
    assert controller.engine.reads == [True]


@pytest.mark.parametrize("unknown_index", [0, 1, 2])
def test_any_unknown_ranked_group_blocks_selection_even_if_another_group_wins(controller, unknown_index):
    ranks = [DraftScore(i, ["support"], 100 - i) for i in range(3)]
    ranks[unknown_index].unknown_ids = ["unknown"]
    controller.advisor = SimpleNamespace(rank=lambda *args: ranks)
    with pytest.raises(RuntimeError, match="未识别"):
        controller.tick(draft_scene(), None)
    assert controller.engine.driver.clicks == []
    assert controller.data["pending"] is None


def test_committing_package_preserves_duplicate_card_counts(controller):
    controller.data["pending"] = {"fingerprint": "old pick", "cards": ["support", "support"]}
    controller.commit_pending("next pick")
    assert controller.data["deck"] == ["support", "support"]
    loaded = restart_controller(controller)
    assert loaded.data["deck"] == ["support", "support"]
    assert loaded.data["pending"] is None


@pytest.mark.parametrize("support_counts", [(3, 3, 3), (3, 3, 2), (2, 2, 2)])
@pytest.mark.parametrize("needs_crop", [False, True])
def test_legendary_packages_preview_all_companions_and_preserve_duplicates(controller, monkeypatch, support_counts, needs_crop):
    overview = Scene([box("传说团队", .45, .1)])
    scenes = []
    for count in support_counts:
        rows = [box("2 可靠士兵", .52, .303), box("2 可靠士兵", .52, .349),
                box("2 火焰冲击术", .52, .396)][:count]
        if needs_crop:
            rows[1].text = "无法识别的小字"
        scenes.extend([(Scene([box("包含卡牌", .5, .24), *rows]), count), (overview, count)])
    scenes = iter(scenes)

    def read_scene(save=False):
        scene, count = next(scenes)
        controller.engine.last_frame = mana_gem_frame(count)
        return scene

    controller.engine.read_scene = read_scene
    if needs_crop:
        controller.engine.vision.read_region = lambda *args, **kwargs: Scene([box("可靠士兵", .52, .349)])
    receipts = iter([[], ["legend0"], ["legend0"], ["legend0", "legend1"],
                     ["legend0", "legend1"], ["legend0", "legend1", "legend2"]])
    monkeypatch.setattr(controller, "preview_choices", lambda: next(receipts))
    offered = []

    def rank(offers, deck, hero_class):
        offered.extend(offers)
        return [DraftScore(1, offers[1], 100, ["测试套组"])]

    controller.advisor = SimpleNamespace(rank=rank)
    controller.package_tick(overview)
    expected = [[f"legend{i}", *["support", "support", "spell"][:count]]
                for i, count in enumerate(support_counts)]
    assert offered == expected
    assert controller.engine.driver.clicks.count((.645, .54)) == 3
    assert len(controller.engine.driver.clicks) == 7  # Three previews, three dismissals, one selection.
    assert controller.data["pending"]["cards"] == expected[1]


def test_restart_with_uncommitted_package_dismisses_preview_instead_of_selecting(controller):
    controller.data["hero_class"] = "MAGE"
    scene = Scene([box("包含卡牌", .5, .24), box("选择", .5, .7)])
    assert controller.tick(scene, None)
    assert controller.engine.driver.clicks == [(.645, .54)]
    assert controller.data["pending"] is None


def test_incomplete_package_cannot_commit_a_legendary_before_companions_are_known(controller, monkeypatch):
    overview = Scene([box("传说团队", .45, .1)])
    preview = Scene([box("包含卡牌", .5, .24), box("2 可靠士兵", .52, .303),
                     box("2 无法识别", .52, .349), box("2 火焰冲击术", .52, .396)])
    install_package_previews(controller, monkeypatch, [preview]*3)
    with pytest.raises(RuntimeError, match="全部可见配套"):
        controller.package_tick(overview)
    assert len(controller.engine.driver.clicks) == 6  # All previews read/dismissed; no selection.
    assert controller.data["pending"] is None


def test_missing_ocr_row_cannot_turn_four_card_package_into_three(controller, monkeypatch):
    overview = Scene([box("传说团队", .45, .1)])
    preview = Scene([box("包含卡牌", .5, .24), box("2 可靠士兵", .52, .303),
                     box("2 火焰冲击术", .52, .349)])
    controller.engine.last_frame = mana_gem_frame(3)
    install_package_previews(controller, monkeypatch, [preview]*3)
    with pytest.raises(RuntimeError, match="全部可见配套"):
        controller.package_tick(overview)
    assert len(controller.engine.driver.clicks) == 6
    assert controller.data["pending"] is None


def diagnostic_package_preview():
    # Actual row geometry from 033414; its last two printed characters are not
    # in the OCR model's character table. The observation is not identification.
    return Scene([TextBox("包含卡牌：", .998, .493, .242, .061, .029),
                  TextBox("3", .993, .438, .397, .013, .021),
                  TextBox("粗暴的猫孙", .779, .485, .396, .072, .025)])


def test_unrecognized_package_row_hover_is_diagnostic_only(controller, tmp_path):
    scene = diagnostic_package_preview()
    frame = mana_gem_frame(3)
    e = controller.engine
    e.session_file = tmp_path / "session-test.jsonl"
    moved, events = [], []
    e.driver.move = moved.append
    e.read_scene = lambda **kwargs: Scene([box("still unrecognized", .5, .4)])
    e.emit = lambda event, **data: events.append((event, data))
    assert controller.diagnose_package_row(scene, frame, .396, [scene.boxes[2]], "legend2", 2)
    assert moved == [(.485, .396)] and not e.driver.clicks
    assert controller.data["pending"] is None and controller.data["deck"] == []
    assert (tmp_path / "session-test-package-2-row-396-before.png").exists()
    assert (tmp_path / "session-test-package-2-row-396-hover.png").exists()
    assert next(data for _, data in events if "row_cost" in data)["row_cost"] == 3
    assert (tmp_path / "session-test-package-2-row-396-hover-retry1.png").exists()
    assert (tmp_path / "session-test-package-2-row-396-hover-retry2.png").exists()


@pytest.mark.parametrize("change", ["no_heading", "weak_heading", "no_cost", "weak_cost", "cost_other_row",
                                    "two_costs", "two_rows", "off_row", "outside_column", "tiny", "weak_title"])
def test_package_diagnostic_requires_one_bound_title_cost_row(controller, change):
    scene = diagnostic_package_preview()
    row = scene.boxes[2]
    candidates = [row]
    if change == "no_heading": scene.boxes.pop(0)
    if change == "weak_heading": scene.boxes[0].score = .8
    if change == "no_cost": scene.boxes.pop(1)
    if change == "weak_cost": scene.boxes[1].score = .8
    if change == "cost_other_row": scene.boxes[1].y = .35
    if change == "two_costs": scene.boxes.append(scene.boxes[1])
    if change == "two_rows": candidates.append(row)
    if change == "off_row": row.y = .35
    if change == "outside_column": row.x = .7
    if change == "tiny": row.height = .005
    if change == "weak_title": row.score = .5
    controller.engine.driver.move = lambda point: pytest.fail("unbound row cannot be hovered")
    assert not controller.diagnose_package_row(scene, mana_gem_frame(3), .396, candidates, "legend2", 2)
    assert not controller.engine.driver.clicks and controller.data["pending"] is None


def test_package_diagnostic_propagates_f8_without_capture_or_choice(controller):
    from lushi.driver import EmergencyStop
    scene = diagnostic_package_preview()
    controller.engine.driver.move = lambda point: (_ for _ in ()).throw(EmergencyStop("F8"))
    controller.engine.read_scene = lambda **kwargs: pytest.fail("stop must propagate")
    with pytest.raises(EmergencyStop):
        controller.diagnose_package_row(scene, mana_gem_frame(3), .396, [scene.boxes[2]], "legend2", 2)
    assert not controller.engine.driver.clicks and controller.data["pending"] is None


def test_verified_hover_fills_only_missing_package_slot_before_all_groups_are_ranked(controller, monkeypatch):
    overview = Scene([box("传说团队", .45, .1)])
    preview = Scene([box("包含卡牌", .5, .24), box("2 可靠士兵", .52, .303),
                     box("未知复杂标题", .52, .349), box("2 火焰冲击术", .52, .396)])
    scenes = iter([preview, overview]*3)
    controller.engine.read_scene = lambda **kwargs: next(scenes)
    controller.engine.last_frame = mana_gem_frame(3)
    controller.engine.vision.read_region = lambda *args, **kwargs: Scene([])
    receipts = iter([[], ["legend0"], ["legend0"], ["legend0", "legend1"],
                     ["legend0", "legend1"], ["legend0", "legend1", "legend2"]])
    monkeypatch.setattr(controller, "preview_choices", lambda: next(receipts))
    hovered, ranked = [], []
    def recover(*args):
        hovered.append(args[2])
        return controller.engine.cards.get("support")
    monkeypatch.setattr(controller, "diagnose_package_row", recover)
    controller.advisor = SimpleNamespace(rank=lambda offers, *args: ranked.append(offers)
                                         or [DraftScore(2, offers[2], 1, [])])
    controller.package_tick(overview)
    assert hovered == [.349]*3
    assert ranked == [[[f"legend{i}", "support", "support", "spell"] for i in range(3)]]
    assert controller.data["pending"]["cards"] == ["legend2", "support", "support", "spell"]
    assert len(controller.engine.driver.clicks) == 7


def test_multiple_unknown_package_rows_never_hover_or_commit(controller, monkeypatch):
    overview = Scene([box("传说团队", .45, .1)])
    preview = Scene([box("包含卡牌", .5, .24), box("2 可靠士兵", .52, .303),
                     box("未知复杂标题", .52, .349), box("另一未知标题", .52, .396)])
    install_package_previews(controller, monkeypatch, [preview]*3)
    controller.engine.last_frame = mana_gem_frame(3)
    controller.engine.vision.read_region = lambda *args, **kwargs: Scene([])
    monkeypatch.setattr(controller, "diagnose_package_row", lambda *args: pytest.fail("ambiguous missing rows"))
    with pytest.raises(RuntimeError, match="全部可见配套"):
        controller.package_tick(overview)
    assert len(controller.engine.driver.clicks) == 6 and controller.data["pending"] is None


def install_package_previews(controller, monkeypatch, previews, *, returns=None, receipts=None):
    overview = Scene([box("传说团队", .45, .1)])
    returns = returns or [overview]*3
    scenes = iter(item for pair in zip(previews, returns) for item in pair)
    controller.engine.read_scene = lambda **kwargs: next(scenes)
    replies = iter(receipts or [[], ["legend0"], ["legend0"], ["legend0", "legend1"],
                               ["legend0", "legend1"], ["legend0", "legend1", "legend2"]])
    monkeypatch.setattr(controller, "preview_choices", lambda: next(replies))


def complete_package_preview():
    return Scene([box("包含卡牌", .5, .24), box("2 可靠士兵", .52, .303),
                  box("2 可靠士兵", .52, .349), box("2 火焰冲击术", .52, .396)])


@pytest.mark.parametrize("excluded_index", [0, 1, 2])
@pytest.mark.parametrize("rank_index", [0, 1])
def test_one_unrecognized_package_is_excluded_with_original_slot_mapping(controller, monkeypatch, excluded_index, rank_index):
    previews = [complete_package_preview() for _ in range(3)]
    previews[excluded_index].boxes[2].text = "无法识别的复杂标题"
    install_package_previews(controller, monkeypatch, previews)
    ranked = []
    def rank(offers, *args):
        ranked.append(offers)
        return [DraftScore(rank_index, offers[rank_index], 100, ["完整组比较"])]
    controller.advisor = SimpleNamespace(rank=rank)
    controller.package_tick(Scene([]))
    available = [i for i in range(3) if i != excluded_index]
    assert ranked == [[[f"legend{i}", "support", "support", "spell"] for i in available]]
    selected = available[rank_index]
    assert controller.engine.driver.clicks[-1] == [(.282, .32), (.416, .32), (.552, .32)][selected]
    assert len(controller.engine.driver.clicks) == 7
    assert controller.data["pending"]["cards"] == ranked[0][rank_index]
    fingerprint = json.loads(controller.data["pending"]["fingerprint"])
    assert len(fingerprint) == 3 and fingerprint[excluded_index] is None
    event = next(event for event in controller.engine.events if "evaluated_indices" in event)
    assert event["evaluated_indices"] == available and event["selected"] == selected
    assert event["excluded"] == [{"index": excluded_index, "main": f"legend{excluded_index}",
                                  "reason": "配套卡牌识别不完整，未参与评分"}]


@pytest.mark.parametrize("unknown_indices", [(0, 1), (0, 2), (1, 2)])
def test_two_unrecognized_packages_stop_without_scoring_or_selection(controller, monkeypatch, unknown_indices):
    previews = [complete_package_preview() for _ in range(3)]
    for index in unknown_indices:
        previews[index].boxes[2].text = "无法识别的复杂标题"
    install_package_previews(controller, monkeypatch, previews)
    controller.advisor = SimpleNamespace(rank=lambda *args: pytest.fail("fewer than two complete groups"))
    with pytest.raises(RuntimeError, match="至少两组"):
        controller.package_tick(Scene([]))
    assert len(controller.engine.driver.clicks) == 6 and controller.data["pending"] is None


@pytest.mark.parametrize("failure", ["receipt", "return", "f8", "input"])
def test_package_navigation_and_input_failure_cannot_be_downgraded(controller, monkeypatch, failure):
    from lushi.driver import EmergencyStop
    previews = [complete_package_preview() for _ in range(3)]
    previews[0].boxes[2].text = "无法识别的复杂标题"
    install_package_previews(controller, monkeypatch, previews,
        returns=[Scene([])]*3 if failure == "return" else None,
        receipts=[[], []] if failure == "receipt" else None)
    if failure in ("f8", "input"):
        error = EmergencyStop("F8") if failure == "f8" else RuntimeError("input failed")
        controller.engine.driver.click = lambda point: (_ for _ in ()).throw(error)
    controller.advisor = SimpleNamespace(rank=lambda *args: pytest.fail("navigation failed"))
    with pytest.raises(RuntimeError):
        controller.package_tick(Scene([]))
    assert controller.data["pending"] is None
    assert len(controller.engine.driver.clicks) <= 2


@pytest.mark.parametrize("success_attempt", [0, 1, 2, None])
def test_package_hover_retries_each_complete_frame_with_same_original_binding(controller, monkeypatch, success_attempt):
    e = controller.engine
    scene, before = diagnostic_package_preview(), mana_gem_frame(3)
    calls, reads = [], []
    def read_scene(**kwargs):
        next_scene = Scene([box(str(len(reads)), .7, .4)])
        e.last_frame = Image.new("RGB", (20+len(reads), 20))
        reads.append((next_scene, e.last_frame))
        return next_scene
    def recover(preview, original, new_scene, new_frame, row, slot, cost, main):
        assert preview is scene and original is before and row is scene.boxes[2]
        assert (slot, cost, main) == (.396, 3, "legend2")
        assert (new_scene, new_frame) == reads[-1]
        calls.append((new_scene, new_frame))
        return {"id": "support"} if len(calls)-1 == success_attempt else None
    e.read_scene = read_scene
    monkeypatch.setattr(controller, "recover_package_hover", recover)
    result = controller.diagnose_package_row(scene, before, .396, [scene.boxes[2]], "legend2", 2)
    assert len(calls) == (3 if success_attempt is None else success_attempt+1)
    assert result == (True if success_attempt is None else {"id": "support"})
    assert e.driver.moves == [(.485, .396)] and not e.driver.clicks


@pytest.mark.parametrize("failure", ["f8", "license", "capture"])
def test_package_hover_retry_propagates_guard_and_capture_errors(controller, monkeypatch, failure):
    from lushi.driver import EmergencyStop
    from lushi.licensing import LicenseError
    e = controller.engine
    scene = diagnostic_package_preview()
    error = EmergencyStop("F8") if failure == "f8" else LicenseError("expired") if failure == "license" else RuntimeError("capture failed")
    reads = []
    def read_scene(**kwargs):
        if reads:
            raise error
        reads.append(True)
        return scene
    e.read_scene = read_scene
    monkeypatch.setattr(controller, "recover_package_hover", lambda *args: None)
    with pytest.raises(type(error)):
        controller.diagnose_package_row(scene, mana_gem_frame(3), .396, [scene.boxes[2]], "legend2", 2)
    assert e.driver.moves == [(.485, .396)] and not e.driver.clicks


@pytest.fixture
def goal_controller(controller, tmp_path):
    controller.close()
    engine = controller.engine
    engine.config.arena_ticket_goal = 2
    engine.config.arena_task_id = "controller-ticket-test"
    log = tmp_path / "Logs" / "Hearthstone_2026_11_16_00_06_50" / "Arena.log"
    log.parent.mkdir(parents=True)
    log.write_text("D 00:00:00 DraftManager.OnChoicesAndContents - Draft Deck ID: 9570986318, Hero Card = HERO_06aq\n"
                   "D 00:00:01 SetDraftMode - NO_ACTIVE_DRAFT\n", encoding="utf-8")
    result = ArenaController(engine)
    result.test_log = log
    yield result
    result.close()


def append_arena_log(controller, *lines):
    with controller.test_log.open("a", encoding="utf-8") as stream:
        stream.write("\n".join(lines) + "\n")


def ready_scene(tickets="27张通票"):
    return Scene([box("竞技模式", .407, .026), box("最佳奖励", .414, .327),
                  box(tickets, .747, .464), box("当前游戏", .406, .688),
                  box("开始", .753, .765), box("查看套牌", .519, .874)])


def test_goal_reserves_before_input_and_failed_click_is_not_repeated_after_restart(goal_controller):
    c, e = goal_controller, goal_controller.engine
    calls = []

    def fail_click(point):
        stored = json.loads(c.ticket_task.path.read_text(encoding="utf-8"))
        assert stored["pending"]["tickets_before"] == 28
        assert stored["entries"] == []
        calls.append(point)
        raise RuntimeError("simulated unavailable input")

    e.driver.click = fail_click
    with pytest.raises(RuntimeError, match="unavailable input"):
        c.tick(entry_scene("28张通票"), None)
    assert c.entries == 0 and c.ticket_progress()["pending"]
    assert calls == [(.78, .9)]  # The explicit usage button wins over its balance label.
    c.close()
    restarted = ArenaController(e)
    try:
        assert restarted.tick(entry_scene("28张通票"), None)
        restarted.waiting_at -= 21
        with pytest.raises(RuntimeError, match="避免重复消耗"):
            restarted.tick(entry_scene("28张通票"), None)
        assert calls == [(.78, .9)]
    finally:
        restarted.close()


def test_goal_does_not_draft_before_fresh_entry_receipt(goal_controller):
    c, e = goal_controller, goal_controller.engine
    c.tick(entry_scene("28张通票"), None)
    before = len(e.driver.clicks)
    assert c.tick(draft_scene(), None)
    assert len(e.driver.clicks) == before
    assert c.ticket_progress()["pending"]
    c.waiting_at -= 21
    with pytest.raises(RuntimeError, match="新轮次回执"):
        c.tick(draft_scene(), None)
    assert len(e.driver.clicks) == before


def test_goal_uses_real_entry_receipt_and_ignores_session_match_limit(goal_controller):
    c, e = goal_controller, goal_controller.engine
    e.stats["games"] = 50  # Ordinary session limit is one game in this fixture.
    c.tick(entry_scene("28张通票"), None)
    assert c.entries == 0
    append_arena_log(c, "D 00:01:00 DraftManager.OnBegin - Got new draft deck with ID: 10001",
                     "D 00:01:00 SetDraftMode - ACTIVE_DRAFT_DECK")
    assert c.tick(ready_scene(), None)
    assert c.entries == 1
    assert c.ticket_task.data["entries"][0]["tickets_after"] == 27
    assert not e.stop_event.is_set()
    assert e.driver.clicks[-1] == (.753, .765)
    assert any(event.get("draft_id") == "10001" for event in e.events)


def test_goal_continues_existing_run_without_counting_or_spending_ticket(goal_controller):
    c, e = goal_controller, goal_controller.engine
    e.stats["games"] = 50
    append_arena_log(c, "D 00:01:00 SetDraftMode - ACTIVE_DRAFT_DECK")
    assert c.tick(ready_scene("28张通票"), None)
    assert c.entries == 0 and not c.ticket_progress()["pending"]
    assert e.driver.clicks == [(.753, .765)]


def test_goal_finishes_after_last_new_run_rewards_without_eleventh_entry(goal_controller):
    c, e = goal_controller, goal_controller.engine
    for index in range(2):
        c.tick(entry_scene(f"{28-index}张通票"), None)
        append_arena_log(c, f"D 00:01:00 DraftManager.OnBegin - Got new draft deck with ID: {10001+index}",
                         "D 00:01:00 SetDraftMode - ACTIVE_DRAFT_DECK")
        assert c.tick(ready_scene(f"{27-index}张通票"), None)
        assert not e.stop_event.is_set()
        append_arena_log(c, "D 00:02:00 SetDraftMode - IN_REWARDS",
                         "D 00:02:10 SetDraftMode - NO_ACTIVE_DRAFT")
    before = list(e.driver.clicks)
    assert c.tick(entry_scene("27张通票"), None)  # Reward may have returned a ticket.
    assert c.ticket_progress() == dict(task_id="controller-ticket-test", target=2,
                                       confirmed=2, pending=False, completed=True)
    assert e.stop_event.is_set()
    assert e.driver.clicks == before


@pytest.mark.parametrize("boxes", [
    [box("28张通票", .78, .84, score=.84)],
    [box("28张通票", .78, .84), box("23张通票", .75, .75)],
    [box("预计获得28张通票", .78, .84)],
])
def test_uncertain_ticket_balance_never_reserves_or_clicks(goal_controller, boxes):
    c = goal_controller
    scene = Scene([box("最佳奖励", .75, .24), *boxes, box("使用通票", .78, .9)])
    with pytest.raises(RuntimeError, match="通票"):
        c.tick(scene, None)
    assert not c.ticket_progress()["pending"]
    assert not c.engine.driver.clicks


def test_goal_missing_entry_receipt_does_not_claim_spent_ticket_in_events(goal_controller):
    c = goal_controller
    c.tick(entry_scene("28张通票"), None)
    assert c.ticket_progress()["confirmed"] == 0
    assert not any("已通过新轮次" in event.get("message", "") for event in c.engine.events)
    assert c.engine.events[-1]["message"] == "已记录通票入场请求，等待新轮次回执"


def test_live_split_one_ticket_button_uses_price_and_balance_independently(goal_controller):
    # OCR positions observed in session-20261116-002803-error.png.
    scene = Scene([box("最佳奖励", .414, .327), box("28张通票", .747, .464, .992),
                   box("1", .7565, .75625, .980), box("通票", .75423, .8175, .975)])
    assert goal_controller.tick(scene, None)
    assert goal_controller.engine.driver.clicks == [(.75423, .8175)]
    pending = goal_controller.ticket_task.data["pending"]
    assert pending["payment_cost"] == 1 and pending["tickets_before"] == 28
    assert pending["button_text"] == "1通票"
    assert goal_controller.entries == 0


@pytest.mark.parametrize("price,score,x", [("2", .99, .7565), ("1", .84, .7565), ("1", .99, .5)])
def test_split_price_requires_high_confidence_one_in_same_column(goal_controller, price, score, x):
    scene = Scene([box("最佳奖励", .414, .327), box("28张通票", .747, .464, .992),
                   box(price, x, .75625, score), box("通票", .75423, .8175, .975)])
    with pytest.raises(RuntimeError, match="入场按钮"):
        goal_controller.tick(scene, None)
    assert not goal_controller.engine.driver.clicks
    assert not goal_controller.ticket_progress()["pending"]


def test_missing_full_frame_price_uses_original_frame_and_exact_ticket_label(goal_controller):
    c, e = goal_controller, goal_controller.engine
    calls = []
    scene = Scene([box("最佳奖励", .414, .327), box("27张通票", .747, .464, .992),
                   box("通票", .75423, .8175, .975)])
    e.vision.read_ticket_cost = lambda frame, point: calls.append((frame, point)) or 1
    assert c.tick(scene, None)
    assert calls == [(e.last_frame, (.75423, .8175))]
    assert e.driver.clicks == [(.75423, .8175)]
    assert c.ticket_task.data["pending"]["payment_cost"] == 1
    assert c.ticket_task.data["pending"]["tickets_before"] == 27
    assert c.entries == 0


@pytest.mark.parametrize("cost", [0, 2, None, True, 1.0, "1"])
def test_local_ticket_cost_must_be_strict_integer_one(goal_controller, cost):
    c, e = goal_controller, goal_controller.engine
    e.vision.read_ticket_cost = lambda frame, point: cost
    scene = Scene([box("最佳奖励", .414, .327), box("27张通票", .747, .464),
                   box("通票", .75423, .8175, .975)])
    with pytest.raises(RuntimeError, match="入场按钮"):
        c.tick(scene, None)
    assert not e.driver.clicks
    assert not c.ticket_progress()["pending"]


@pytest.mark.parametrize("price,score", [("1", .99), ("0", .99), ("2", .99)])
def test_local_ticket_cost_does_not_override_any_full_frame_numeral(goal_controller, price, score):
    c, e = goal_controller, goal_controller.engine
    e.vision.read_ticket_cost = lambda *args: pytest.fail("must not override observed price")
    scene = Scene([box("最佳奖励", .414, .327), box("27张通票", .747, .464),
                   box(price, .7565, .75625, score), box("通票", .75423, .8175, .975)])
    if price == "1" and score >= .85:
        assert c.tick(scene, None)
    else:
        with pytest.raises(RuntimeError, match="入场按钮"):
            c.tick(scene, None)
        assert not e.driver.clicks
        assert not c.ticket_progress()["pending"]


def test_weak_full_frame_one_can_be_corroborated_by_strict_local_cost(goal_controller):
    c, e = goal_controller, goal_controller.engine
    calls = []
    e.vision.read_ticket_cost = lambda frame, point: calls.append(point) or 1
    scene = Scene([box("最佳奖励", .414, .327), box("27张通票", .747, .464),
                   box("1", .7565, .75625, .84), box("通票", .75423, .8175, .975)])
    assert c.tick(scene, None)
    assert calls == [(.75423, .8175)]
    assert c.ticket_task.data["pending"]["payment_cost"] == 1


def retry_entry_scene(price="10", score=.62643):
    boxes = [box("最佳奖励", .414, .327), box("24张通票", .747, .464, .992),
             box("通票", .75423, .8175, .975)]
    if price is not None:
        boxes.append(box(price, .756185, .755625, score))
    return Scene(boxes)


def test_weak_conflicting_price_requires_independent_new_frame_before_reserving(goal_controller):
    c, e = goal_controller, goal_controller.engine
    original, fresh = object(), object()
    e.last_frame = original
    reads, cost_frames = [], []

    def read_scene():
        assert not c.ticket_progress()["pending"] and not e.driver.clicks
        reads.append(True)
        e.last_frame = fresh
        return retry_entry_scene(None)

    e.read_scene = read_scene
    e.vision.read_ticket_cost = lambda frame, point: cost_frames.append(frame) or 1
    assert c.tick(retry_entry_scene(), None)
    assert reads == [True] and cost_frames == [fresh]
    assert e.driver.clicks == [(.75423, .8175)]
    assert c.ticket_task.data["pending"]["tickets_before"] == 24


def test_repeated_weak_conflicting_price_stops_after_two_recaptures(goal_controller):
    c, e = goal_controller, goal_controller.engine
    reads = []
    e.read_scene = lambda: reads.append(True) or retry_entry_scene()
    e.vision.read_ticket_cost = lambda *args: pytest.fail("a conflicting frame remains rejected")
    with pytest.raises(RuntimeError, match="入场按钮"):
        c.tick(retry_entry_scene(), None)
    assert len(reads) == 2
    assert not e.driver.clicks and not c.ticket_progress()["pending"]


@pytest.mark.parametrize("price", ["0", "2", "10"])
def test_clear_non_one_price_is_not_overridden_or_retried(goal_controller, price):
    c, e = goal_controller, goal_controller.engine
    e.read_scene = lambda: pytest.fail("do not retry a clear different price")
    e.vision.read_ticket_cost = lambda *args: pytest.fail("do not override a different price")
    with pytest.raises(RuntimeError, match="入场按钮"):
        c.tick(retry_entry_scene(price, .99), None)
    assert not e.driver.clicks and not c.ticket_progress()["pending"]


def test_coin_price_is_not_retried_as_a_ticket_price(goal_controller):
    c, e = goal_controller, goal_controller.engine
    scene = Scene([box("最佳奖励", .414, .327), box("24张通票", .747, .464),
                   box("150金币", .75423, .8175)])
    e.read_scene = lambda: pytest.fail("do not reinterpret a coin price")
    with pytest.raises(RuntimeError, match="入场按钮"):
        c.tick(scene, None)
    assert not e.driver.clicks and not c.ticket_progress()["pending"]


def test_entry_retry_propagates_stop_before_reservation(goal_controller):
    c, e = goal_controller, goal_controller.engine
    from lushi.driver import EmergencyStop

    def stop(_):
        raise EmergencyStop("F8")

    e.pause = stop
    e.read_scene = lambda: pytest.fail("stop must precede re-capture")
    with pytest.raises(EmergencyStop, match="F8"):
        c.tick(retry_entry_scene(), None)
    assert not e.driver.clicks and not c.ticket_progress()["pending"]


@pytest.mark.parametrize("text,score,entry", [("通票", .84, True), ("购买通票", .99, True), ("通票", .99, False)])
def test_local_price_reader_needs_entry_page_and_exact_confident_ticket_label(text, score, entry):
    scene = Scene([box("最佳奖励" if entry else "其他界面", .414, .327),
                   box("27张通票", .747, .464), box(text, .75423, .8175, score)])
    assert ArenaController.ticket_payment(scene, lambda *args: pytest.fail("no price authorization")) is None


def test_ordinary_controller_blocks_concurrent_ordinary_and_goal_runs(controller):
    with pytest.raises(RuntimeError, match="另一个进程"):
        ArenaController(controller.engine)
    controller.engine.config.arena_ticket_goal = 2
    controller.engine.config.arena_task_id = "another-goal"
    with pytest.raises(RuntimeError, match="另一个进程"):
        ArenaController(controller.engine)


def test_goal_controller_blocks_ordinary_mode_and_pending_survives_mode_switch(goal_controller):
    c, e = goal_controller, goal_controller.engine
    c.tick(entry_scene("28张通票"), None)
    e.config.arena_ticket_goal = 0
    with pytest.raises(RuntimeError, match="另一个进程"):
        ArenaController(e)
    c.close()
    with pytest.raises(RuntimeError, match="待确认入场"):
        ArenaController(e)
    e.config.arena_ticket_goal = 2
    restored = ArenaController(e)
    try:
        assert restored.ticket_progress()["pending"] is True
        assert restored.ticket_progress()["confirmed"] == 0
    finally:
        restored.close()


def misread_hero_scene():
    return Scene([box("选择英雄：", .42, .15), box("圣骑士", .270833, .434375),
                  TextBox("萨满条司", .925, .420898, .434375, .046224, .02625),
                  box("死亡骑士", .566732, .434375),
                  box("摩戈尔·福尔摩斯", .418945, .505)])


@pytest.mark.parametrize("fixture,classes,bounds,point", [
    ("arena-heroes-20261116-011050.png", ["PALADIN", "SHAMAN", "DEATHKNIGHT"],
     (.3947864583333333, .41825, .4470104166666667, .4505), (.4208984375, .314375)),
    ("arena-heroes-20261116-015003.png", ["SHAMAN", "PRIEST", "DRUID"],
     (.24439583333333334, .41825, .2966197916666667, .4505), (.2705078125, .314375)),
])
def test_real_hero_frame_rereads_exact_class_once_and_shares_corrected_scene(
        controller, monkeypatch, fixture, classes, bounds, point):
    frame = Image.open(Path(__file__).parent / "fixtures" / fixture)
    vision = Vision()
    scene = vision.read(frame)
    assert scene.kind == "arena_heroes"
    assert any(box.text == "萨满条司" for box in scene.boxes)
    assert controller.hero_choices(scene) == []
    calls, offered = [], []
    original = vision.read_card_title

    def read_title(image, bounds):
        calls.append((image, bounds))
        return original(image, bounds)

    controller.engine.vision = vision
    controller.engine.last_frame = frame
    monkeypatch.setattr(vision, "read_card_title", read_title)
    monkeypatch.setattr(controller.advisor, "choose_class",
                        lambda classes: (offered.append(classes) or "SHAMAN", "test"))
    assert controller.tick(scene, None)
    assert offered == [classes]
    assert len(calls) == 1 and calls[0][0] is frame
    assert calls[0][1] == pytest.approx(bounds)
    assert controller.data["hero_class"] == "SHAMAN"
    assert controller.engine.driver.clicks[0] == pytest.approx(point)


def test_hero_transition_retries_fresh_frame_with_full_heading_and_three_classes(controller):
    frames = [Scene([box("构筑套牌", .42, .1)]),
              Scene([box("选择英雄", .42, .15), box("萨满祭司", .27, .434),
                     box("牧师", .42, .434), box("德鲁伊", .566, .434)])]
    reads = []
    controller.engine.read_scene = lambda save=False: reads.append(save) or frames.pop(0)
    assert controller.tick(misread_hero_scene(), None)
    assert reads == [False, True]
    assert controller.data["hero_pending"]
    assert len(controller.engine.driver.clicks) == 1


@pytest.mark.parametrize("heading", [True, False])
def test_hero_frame_retries_are_bounded_and_never_accept_missing_evidence(controller, heading):
    classes = [box("萨满祭司", .27, .434), box("牧师", .42, .434)]
    if heading:
        classes.insert(0, box("选择英雄", .42, .15))
    else:
        classes.append(box("德鲁伊", .566, .434))
    reads = []
    controller.engine.read_scene = lambda save=False: reads.append(save) or Scene(classes)
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(misread_hero_scene(), None)
    assert reads == [False, True]
    assert controller.engine.driver.clicks == []
    assert not controller.data["hero_pending"]


@pytest.mark.parametrize("text,score", [("萨满条司", .99), ("萨满祭司", .84), ("不明职业", .99)])
def test_hero_title_reread_still_needs_exact_high_confidence_class(controller, text, score):
    controller.engine.vision.read_card_title = lambda *args: Scene([box(text, .420898, .434375, score)])
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(misread_hero_scene(), None)
    assert controller.engine.driver.clicks == []
    assert not controller.data["hero_pending"]


def test_hero_near_name_is_not_a_class_alias_without_pixel_reread(controller):
    assert "萨满条司" not in __import__("lushi.arena", fromlist=["CLASS_NAMES"]).CLASS_NAMES
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(misread_hero_scene(), None)
    assert controller.engine.driver.clicks == []


def test_two_visible_classes_do_not_infer_the_missing_third(controller):
    scene = Scene([box("选择英雄", .42, .15), box("圣骑士", .27, .434), box("死亡骑士", .566, .434)])
    controller.engine.vision.read_card_title = lambda *args: pytest.fail("no observed third label to reread")
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(scene, None)
    assert controller.engine.driver.clicks == []


@pytest.mark.parametrize("classes", [
    [box("圣骑士", .28, .434), box("圣骑士", .42, .434), box("死亡骑士", .56, .434)],
    [box("圣骑士", .28, .434), box("萨满祭司", .30, .434), box("死亡骑士", .56, .434)],
])
def test_hero_selection_requires_three_distinct_classes_in_three_columns(controller, classes):
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(Scene([box("选择英雄", .42, .15), *classes]), None)
    assert controller.engine.driver.clicks == []


def test_incomplete_hero_reread_does_not_clear_old_deck_or_choose(controller):
    controller.data.update(deck=["support"] * 30, hero_class="MAGE")
    controller.engine.vision.read_card_title = lambda *args: Scene([])
    with pytest.raises(RuntimeError, match="完整三个英雄"):
        controller.tick(misread_hero_scene(), None)
    assert controller.data["deck"] == ["support"] * 30
    assert controller.data["hero_class"] == "MAGE"
    assert controller.engine.driver.clicks == []


def test_real_signature_bottom_title_recovers_all_three_draft_columns(controller, monkeypatch):
    frame = Image.open(Path(__file__).parent / "fixtures" / "draft-signature-20261116-015442.png")
    cards = Cards()
    vision = Vision()
    scene = vision.read(frame)
    controller.engine.cards, controller.engine.vision, controller.engine.last_frame = cards, vision, frame
    controller.resolver = CardNameResolver(cards)
    controller.data.update(hero_class="PRIEST", deck=["support"]*20)
    offers_seen = []
    def rank(offers, deck, hero):
        offers_seen.append(offers)
        return [DraftScore(2, offers[2], 1)]
    monkeypatch.setattr(controller.advisor, "rank", rank)
    assert controller.tick(scene, None)
    assert [[cards.get(cid)["name"] for cid in offered] for offered in offers_seen[0]] == [
        ["恐狼前锋"], ["白鸽学徒"], ["流沙巨口"]]
    assert controller.engine.driver.clicks == [pytest.approx((.5533854166666666, .465))]
    assert controller.data["pending"]["cards"] == ["TIME_053"]
    assert len(controller.data["deck"]) == 20  # Not committed without the next real counter.
    assert controller.entries == 0 and not controller.entry_pending
    assert any(e.get("printed_stats") == {"cost": 3, "attack": 7, "health": 2}
               for e in controller.engine.events)


@pytest.mark.parametrize("change", ["heading", "side_list", "tribe", "rules_block", "near_name", "low_score",
                                    "different_reread", "weak_reread", "cost", "attack", "health", "missing_stats"])
def test_signature_title_requires_isolated_exact_name_and_all_matching_stats(controller, change):
    card = {"id": "TIME_053", "name": "流沙巨口", "collectible": True, "type": "MINION",
            "cost": 3, "attack": 7, "health": 2}
    controller.resolver = CardNameResolver(Cards(data=[card]))
    label = TextBox("流沙巨口", .99, .553, .465, .042, .025)
    scene = Scene([box("为你的套牌选择一张牌：", .42, .13), label])
    stats = {"cost": 3, "attack": 7, "health": 2}
    reread = TextBox("流沙巨口", .95, .553, .465)
    if change == "heading": scene.boxes[0].text = "构筑套牌"
    if change == "side_list": label.x = .75
    if change == "tribe": label.y = .499
    if change == "rules_block": scene.boxes.append(box("召唤一个随从", .552, .435))
    if change == "near_name": label.text = "流沙巨嘴"
    if change == "low_score": label.score = .84
    if change == "different_reread": reread.text = "受伤的搬运工"
    if change == "weak_reread": reread.score = .84
    if change in stats: stats[change] += 1
    if change == "missing_stats": stats = None
    controller.engine.vision = SimpleNamespace(read_card_title=lambda *a: Scene([reread]),
                                               read_signature_card_stats=lambda *a: stats)
    assert controller.signature_draft_title(scene, .552) == []
    assert controller.engine.driver.clicks == []


def test_real_complex_draft_title_needs_native_reads_complete_rules_and_stats(controller, monkeypatch):
    frame = Image.open(Path(__file__).parent / "fixtures" / "draft-puffer-20261116-020731.png")
    cards, vision = Cards(), Vision()
    scene = vision.read(frame)
    controller.engine.cards, controller.engine.vision, controller.engine.last_frame = cards, vision, frame
    controller.resolver = CardNameResolver(cards)
    controller.data.update(hero_class="PRIEST", deck=["support"]*21)
    assert any(b.text == "膨水鲜" for b in scene.boxes)
    assert controller.resolver.resolve("膨水鲜") is None
    offers_seen = []
    def rank(offers, deck, hero):
        offers_seen.append(offers)
        return [DraftScore(1, offers[1], 1)]
    monkeypatch.setattr(controller.advisor, "rank", rank)
    assert controller.tick(scene, None)
    assert [[cards.get(cid)["name"] for cid in offered] for offered in offers_seen[0]] == [
        ["平心静气"], ["膨水鳐"], ["纠缠宿命"]]
    assert len(controller.engine.driver.clicks) == 1
    assert .39 < controller.engine.driver.clicks[0][0] < .44
    assert controller.data["pending"]["cards"] == ["BE_193"]
    assert len(controller.data["deck"]) == 21 and controller.entries == 0
    assert any(e.get("printed_stats") == {"cost": 1, "attack": 1, "health": 2}
               and e.get("message", "").startswith("原生双色标题") for e in controller.engine.events)


@pytest.mark.parametrize("change", ["rules", "stats", "name", "confidence", "sidebar", "duplicate", "heading"])
def test_native_draft_title_cannot_identify_a_card_without_joint_evidence(controller, change):
    card = {"id": "BE_193", "name": "膨水鳐", "type": "MINION", "collectible": True,
            "cost": 1, "attack": 1, "health": 2, "text": "剧毒"}
    controller.resolver = CardNameResolver(Cards(data=[card]))
    anchor = TextBox("膨水鲜", .749, .416, .369, .04, .0375)
    scene = Scene([box("选择一张卡牌", .42, .13), anchor])
    native = TextBox("膨水蟹", .833, .416, .369)
    rules, stats = "剧毒", {"cost": 1, "attack": 1, "health": 2}
    if change == "rules": rules = "剧毒嘲讽"
    if change == "stats": stats["health"] = 3
    if change == "name": native.text = "蓝色鱼"
    if change == "confidence": native.score = .799
    if change == "sidebar": anchor.x = .76
    if change == "duplicate": scene.boxes.append(anchor)
    if change == "heading": scene.boxes[0].text = "构筑套牌"
    controller.engine.vision = SimpleNamespace(read_draft_title_detail=lambda *a: Scene([native]),
                                               read_card_stats_consensus=lambda *a: stats)
    assert controller.draft_title_with_stats(scene, .416, rules) == []
    assert controller.engine.driver.clicks == []
