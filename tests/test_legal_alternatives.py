"""Real full-hand regression: predeclare independent actions, never forgive a mismatch."""
from copy import copy, deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from lushi.cards import Cards
from lushi.config import Config
from lushi.engine import Engine, CardNotRecognized
from lushi.policy import Action, Policy
from lushi.state import Entity, GameState, Option
from lushi.strategy_library import PURE_PALADIN
from lushi.vision import Scene, TextBox


def replay_context(tmp_path, filename, *, mode="arena", title="防晒霜"):
    data = json.loads((Path(__file__).parent / "fixtures" / filename).read_text(encoding="utf-8"))
    s = GameState()
    s.entities = {item["id"]: Entity(**item) for item in data["entities"]}
    s.players = {int(k): v for k, v in data["players"].items()}
    s.local_id = data["local_id"]
    s.game_number, s.game_type = data.get("game_number", 20), data.get("game_type", "GT_ARENA")
    s.format_type = data.get("format_type", "")
    s.options = [Option(**item) for item in data["options"]]
    s.options_id, s.options_version = data["options_id"], data["options_version"]
    s.options_valid, s.options_at = True, time.monotonic()-2
    e = Engine(Config(install_dir=str(tmp_path), mode=mode))
    e.cards = Cards(data=data["cards"])
    e.policy = Policy(e.cards, "balanced")
    if mode == "standard":
        e.policy.bind_deck(s, data["data_version"], data["deck_code"])
    e.policy.choose(s)
    e.follower = SimpleNamespace(generation=5, parser=SimpleNamespace(state=s), poll=lambda: None)
    e.events, e.clicks = [], []
    e.emit_callback = e.events.append
    def click(point, right=False):
        e.events.append(dict(event="click", point=point))
        e.clicks.append(point)
    e.driver = SimpleNamespace(move=lambda p: None, click=click)
    e.pause = lambda seconds: None
    e.layout = SimpleNamespace(entity=lambda state, eid: (.51, .96) if state.entity(eid).zone == "HAND" else (.55, .57),
                               anchor=lambda name: (.59, .57))
    e.read_scene = lambda **kwargs: Scene([TextBox(title, .99, .54, .74, .12, .05), TextBox("结束回合", .99, .8, .45)])
    return e, s


@pytest.fixture
def tokens(tmp_path):
    return replay_context(tmp_path, "paladin-duplicate-tokens-20261116.json")


@pytest.fixture
def scarlets(tmp_path):
    return replay_context(tmp_path, "paladin-scarlet-copies-20261128.json", mode="standard", title="血色斗士")


def action_for(e, s, source=106, target=107):
    p = copy(e.policy)
    p.choose(s)
    return next(a for a in p.last_candidates if a.source == source and a.target == target)


def pending(e, s, a, plan):
    e.pending = dict(action=a, game=s.game_number, generation=e.follower.generation, turn=s.turn,
                     version=s.options_version, sent_version=0, confirmed=False, at=time.monotonic(), retries=0)
    if plan is not None: e.pending["action_alternatives"] = plan


def sent(s, source=115, index=11, **changes):
    s.sent_action_version = 1
    s.last_sent_action = dict(source=source, index=index, target=107, sub_index=-1, kind="POWER", card_id="VAC_917t",
                              options_id=45, options_version=26, matched=True)
    s.last_sent_action.update(changes)


def test_reported_three_scarlet_copies_are_playable_and_alternate_receipt_is_verified(scarlets):
    e, s = scarlets
    assert e.policy.guide == PURE_PALADIN
    e.game_tick(s)
    assert e.clicks == [(.51, .96), (.59, .57)]
    declared = next(i for i, event in enumerate(e.events)
                    if event.get("message") == "计划使用事先核验的合法备选动作集合")
    assert declared < next(i for i, event in enumerate(e.events) if event["event"] == "click")
    allowed = e.pending["action_alternatives"]["allowed"]
    assert [(row["source"], row["option_index"]) for row in allowed] == [(70, 1), (75, 2), (72, 3)]
    assert e.pending["action"].source == 70
    sent(s, source=72, index=3, target=0, card_id="JAIL_328",
         options_id=s.options_id, options_version=s.options_version)
    e.verify_sent(s)
    assert e.pending["confirmed"] and e.pending["actual_source"] == 72
    assert e.events[-1]["outcome"] == "predeclared-alternative"


@pytest.mark.parametrize("change", ["cost", "condition", "age", "draw_tag", "origin", "external_link", "option"])
def test_scarlet_group_requires_matching_live_effects_and_draw_evidence(scarlets, change):
    e, s = scarlets
    a = action_for(e, s, 70, 0)
    latest = s.entity(72)
    if change == "cost":
        latest.tags["COST"] = "1"
    elif change == "condition":
        latest.tags["POWERED_UP"] = "0"
    elif change == "age":
        latest.tags["NUM_TURNS_IN_HAND"] = "2"
    elif change == "draw_tag":
        del latest.tags["1380"]
    elif change == "origin":
        s.entity(34).card_id = "JAIL_035"
    elif change == "external_link":
        s.entity(s.players[s.local_id]).tags["TARGET_ENTITY"] = "72"
    elif change == "option":
        next(o for o in s.options if o.entity_id == 72).error = "REQ_ENOUGH_MANA"
    assert e.legal_alternative_plan(s, a) is None


@pytest.mark.parametrize("source,target,allowed", [(106,107,[(106,8),(115,11)]),
    (90,107,[(90,5),(98,6),(108,9)]), (116,0,[(99,7),(109,10),(116,12)])])
def test_real_token_profiles_have_independent_legal_same_score_actions(tokens, source, target, allowed):
    e,s = tokens
    a = action_for(e,s,source,target)
    before = deepcopy(s.entities)
    plan = e.legal_alternative_plan(s,a)
    assert [(x["source"],x["option_index"]) for x in plan["allowed"]] == allowed
    assert all(x["score"] == a.score and x["target"] == target and x["sub_index"] == -1 for x in plan["allowed"])
    assert s.entities == before
    assert plan["options_id"] == 45 and plan["options_version"] == 26
    # The Whelp at position 10 is allowed only after the active/hand sensitivity scan.
    if source == 116: assert s.entity(source).num("ZONE_POSITION") == len(s.group(s.local_id,"HAND"))


def test_alternative_set_is_logged_before_click_and_carried_to_pending(tokens):
    e,s = tokens
    a = action_for(e,s)
    e.policy = SimpleNamespace(strategy="balanced", choose=lambda state: a)
    e.game_tick(s)
    assert e.clicks == [(.51,.96),(.55,.57)]
    declaration = next(i for i,x in enumerate(e.events) if x.get("message") == "计划使用事先核验的合法备选动作集合")
    assert declaration < next(i for i,x in enumerate(e.events) if x["event"] == "click")
    assert e.pending["action_alternatives"]["allowed"][1]["source"] == 115
    event = next(x for x in e.events if "action" in x)
    assert event["action_alternatives"] == e.pending["action_alternatives"]
    assert "coin_equivalence" not in event
    assert not any(x.get("entity") == 106 and "核对手牌" in x.get("message", "") for x in e.events)


def test_actual_listed_action_is_recorded_then_replanned_after_log_update(tokens):
    e,s = tokens
    a = action_for(e,s)
    pending(e,s,a,e.legal_alternative_plan(s,a))
    sent(s)
    e.verify_sent(s)
    assert e.pending["confirmed"] and e.pending["actual_source"] == 115
    assert e.pending["action"].source == 106
    assert e.events[-1]["outcome"] == "predeclared-alternative"
    assert e.events[-1]["source"] == 115 and e.events[-1]["option_index"] == 11
    s.options_version += 1
    assert e.check_pending(s) and e.pending is None


def test_unlisted_same_name_without_prior_set_still_stops(tokens):
    e,s = tokens
    a=action_for(e,s)
    pending(e,s,a,None);sent(s)
    with pytest.raises(RuntimeError,match="实体106.*实体115"): e.verify_sent(s)
    assert not e.pending["confirmed"]


@pytest.mark.parametrize("changes", [dict(source=106),dict(index=8),dict(target=89),dict(sub_index=0),
    dict(card_id="BE_152t"),dict(kind="END_TURN"),dict(options_id=46),dict(options_version=27),dict(matched=False),dict(source=999)])
def test_actual_receipt_must_match_a_complete_predeclared_tuple(tokens,changes):
    e,s=tokens;a=action_for(e,s);pending(e,s,a,e.legal_alternative_plan(s,a));sent(s,**changes)
    with pytest.raises(RuntimeError,match="执行与预期不符"):e.verify_sent(s)


@pytest.mark.parametrize("field,value", [("game",21),("generation",6),("turn",12),("planned_source",115),
    ("planned_option_index",11),("target",89),("sub_index",0),("profile","UNKNOWN"),("planned_score",0)])
def test_altered_contract_scope_cannot_authorize_receipt(tokens,field,value):
    e,s=tokens;a=action_for(e,s);p=e.legal_alternative_plan(s,a);p[field]=value;pending(e,s,a,p);sent(s)
    with pytest.raises(RuntimeError,match="执行与预期不符"):e.verify_sent(s)


@pytest.mark.parametrize("change", ["card_id","cost","creator","premium","unknown_tag","missing_age","missing_cost",
    "bad_id","illegal_option","duplicate_option","suboption","no_target","different_targets","wrong_score",
    "bad_text","conditional_text","bad_mechanic","enemy_target","wrong_position","stale","no_options"])
def test_unknown_or_incomplete_evidence_does_not_expand_profile(tokens,change):
    e,s=tokens;a=action_for(e,s);other=s.entity(115);o=next(o for o in s.options if o.entity_id==115)
    if change=="card_id":other.card_id="UNKNOWN"
    elif change=="cost":other.tags["COST"]="0"
    elif change=="creator":other.tags["CREATOR"]="66"
    elif change=="premium":other.tags["PREMIUM"]="1"
    elif change=="unknown_tag":
        for eid in (106,115):s.entity(eid).tags["UNMODELLED_EFFECT"]="1"
    elif change=="missing_age":other.tags.pop("NUM_TURNS_IN_HAND")
    elif change=="missing_cost":other.tags.pop("COST")
    elif change=="bad_id":other.tags["ENTITY_ID"]="106"
    elif change=="illegal_option":o.error="NOT_ENOUGH_MANA"
    elif change=="duplicate_option":s.options.append(deepcopy(o))
    elif change=="suboption":o.subs=[Option(0,"POWER",115)]
    elif change=="no_target":o.targets.remove(107)
    elif change=="different_targets":o.targets.remove(89)
    elif change=="wrong_score":a.score+=.1
    elif change=="bad_text":e.cards.get("VAC_917t")["text"]+="抽一张牌。"
    elif change=="conditional_text":e.cards.get("VAC_917t")["text"]="如果你控制随从，"+e.cards.get("VAC_917t")["text"]
    elif change=="bad_mechanic":e.cards.get("VAC_917t")["mechanics"]=["TRADEABLE"]
    elif change=="enemy_target":a.target=11
    elif change=="wrong_position":other.tags["ZONE_POSITION"]="6"
    elif change=="stale":s.options_valid=False
    elif change=="no_options":s.options_id=-1
    assert e.legal_alternative_plan(s,a) is None


@pytest.mark.parametrize("tag", ["ATTACHED","ATTACHED_TO","CREATOR","TARGET_ENTITY","9999"])
def test_external_known_or_numeric_unknown_reference_blocks_all_alternatives(tokens,tag):
    e,s=tokens;a=action_for(e,s)
    s.entities[999]=Entity(999,"EXTERNAL",tags={"ZONE":"PLAY","CARDTYPE":"ENCHANTMENT",tag:"106"})
    assert e.legal_alternative_plan(s,a) is None


@pytest.mark.parametrize("text", ["流放：抽一张牌。","你的最右边手牌获得+1/+1。", "使左侧手牌减费。",
                                     "本牌在手牌中每保留一回合，获得+1/+1。"])
def test_visible_hand_position_or_age_effect_refuses_even_edge_whelp(tokens,text):
    e,s=tokens;a=action_for(e,s,116,0)
    e.cards.get("TTN_076")["text"]=text
    assert e.legal_alternative_plan(s,a) is None


@pytest.mark.parametrize("card_id", ["CATA_186t", "GDB_341", "DINO_137"])
def test_real_adjacent_hand_mechanics_reject_alternative_set(tokens,card_id):
    e,s=tokens;a=action_for(e,s)
    # These complete metadata records were copied from the same public cache
    # as the real match fixture, not invented shorthand effects.
    s.entity(48).card_id=card_id
    assert "相邻" in e.cards.get(card_id)["text"]
    assert e.legal_alternative_plan(s,a) is None


def test_unknown_active_entity_or_outcast_tag_refuses(tokens):
    e,s=tokens;a=action_for(e,s,116,0)
    s.entity(48).tags["OUTCAST"]="1"
    assert e.legal_alternative_plan(s,a) is None
    s.entity(48).tags.pop("OUTCAST")
    s.entities[999]=Entity(999,"",tags={"ZONE":"SECRET","CONTROLLER":"1","CARDTYPE":"SPELL"})
    assert e.legal_alternative_plan(s,a) is None


def test_real_forge_double_power_and_random_tendril_are_not_profiles(tokens):
    e,s=tokens
    assert e.legal_alternative_plan(s,Action("play",55,option_index=1,score=12)) is None
    s.entity(116).card_id="YOG_514"
    assert e.legal_alternative_plan(s,Action("play",116,option_index=12,score=12)) is None


def test_group_change_during_hover_prevents_any_click(tokens):
    e,s=tokens;a=action_for(e,s)
    def hover(*args,**kwargs):
        s.entity(115).tags["COST"]="0"
        return (.51,.96)
    e.locate_hand=hover
    assert e.execute(s,a) is False
    assert not e.clicks and e.play_alternative_plan is None


def test_each_copy_must_have_independently_matching_final_policy_score(tokens,monkeypatch):
    e,s=tokens;a=action_for(e,s)
    original=Policy.choose
    def changed(policy,state):
        result=original(policy,state)
        for candidate in policy.last_candidates:
            if candidate.source==115 and candidate.target==107:candidate.score+=1
        return result
    monkeypatch.setattr(Policy,"choose",changed)
    assert e.legal_alternative_plan(s,a) is None


def test_other_allowed_friendly_target_requires_a_new_explicit_contract(tokens):
    e,s=tokens;a=action_for(e,s,target=89)
    p=e.legal_alternative_plan(s,a)
    assert p["target"]==89 and all(x["target"]==89 for x in p["allowed"])
    pending(e,s,a,p);sent(s,target=107)
    with pytest.raises(RuntimeError,match="执行与预期不符"):e.verify_sent(s)


def test_actual_whelp_alternative_has_no_target_and_its_own_option(tokens):
    e,s=tokens;a=action_for(e,s,116,0)
    pending(e,s,a,e.legal_alternative_plan(s,a))
    sent(s,source=99,index=7,target=0,card_id="WW_816t")
    e.verify_sent(s)
    assert e.pending["actual_source"]==99 and e.pending["action"].source==116


def test_profile_metadata_rejection_does_not_break_unique_normal_play(tokens):
    e,s=tokens
    s.entity(115).tags["ZONE"]="GRAVEYARD"
    hand=s.group(s.local_id,"HAND")
    for i,entity in enumerate(hand,1):entity.tags["ZONE_POSITION"]=str(i)
    a=action_for(e,s)
    assert e.legal_alternative_plan(s,a) is None
    assert e.locate_hand(s,106)==(.51,.96)
    assert not e.clicks


def test_alternative_title_must_be_exact_and_high_confidence(tokens):
    e,s=tokens;a=action_for(e,s);p=e.legal_alternative_plan(s,a)
    e.read_scene=lambda **kwargs:Scene([TextBox("防晒霞",.99,.54,.74,.12,.05)])
    with pytest.raises(CardNotRecognized):e.locate_hand(s,106,alternative_plan=p)
    assert not e.clicks
