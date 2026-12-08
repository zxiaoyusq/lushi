import pytest

from lushi.state import PowerParser


def feed(parser, method, *messages):
    for message in messages:
        parser.feed(f"D 12:00:00.0000000 GameState.{method}() - {message}")


def power(parser, *messages):
    feed(parser, "DebugPrintPower", *messages)


def game(local=1):
    p = PowerParser()
    power(p, "CREATE_GAME", "GameEntity EntityID=1", "tag=STATE value=RUNNING",
          "Player EntityID=2 PlayerID=1", "Player EntityID=3 PlayerID=2")
    feed(p, "DebugPrintGame", "GameType=GT_CASUAL", "FormatType=FT_STANDARD",
         f"PlayerID={local}, PlayerName=Local#1234",
         f"PlayerID={3-local}, PlayerName=UNKNOWN HUMAN PLAYER")
    return p


def test_duplicate_animation_stream_does_not_reset_game():
    p = game()
    number = p.state.game_number
    p.feed("D 12:00:00 PowerTaskList.DebugPrintPower() - CREATE_GAME")
    p.feed("D 12:00:00 PowerTaskList.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=COMPLETE")
    assert p.state.game_number == number
    assert not p.state.complete


def test_show_entity_and_tag_changes_hydrate_card():
    p = game()
    power(p, "FULL_ENTITY - Creating ID=10 CardID=", "tag=ZONE value=DECK", "tag=CONTROLLER value=1",
          "SHOW_ENTITY - Updating Entity=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=10 zone=HAND zonePos=2 cardId= player=1] CardID=TEST_CARD",
          "tag=CARDTYPE value=MINION", "tag=ATK value=3", "tag=HEALTH value=4",
          "TAG_CHANGE Entity=[entityName=测试随从 id=10 zone=HAND zonePos=2 cardId=TEST_CARD player=1] tag=ZONE value=PLAY",
          "TAG_CHANGE Entity=[entityName=测试随从 id=10 zone=PLAY zonePos=1 cardId=TEST_CARD player=1] tag=DAMAGE value=1")
    e = p.state.entity(10)
    assert (e.name, e.card_id, e.kind, e.controller, e.zone, e.health) == ("测试随从", "TEST_CARD", "MINION", 1, "PLAY", 3)


def test_only_legal_targets_are_available():
    p = game()
    feed(p, "DebugPrintOptions", "id=3",
         "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
         "option 1 type=POWER mainEntity=[entityName=法术 id=10 zone=HAND zonePos=1 cardId=SPELL player=1] error=NONE errorParam=",
         "target 0 entity=[entityName=敌方 id=20 zone=PLAY zonePos=1 cardId=ENEMY player=2] error=NONE errorParam=",
         "target 1 entity=[entityName=我方 id=30 zone=PLAY zonePos=1 cardId=ALLY player=1] error=REQ_ENEMY_TARGET errorParam=",
         "option 2 type=POWER mainEntity=[entityName=法术二 id=11 zone=HAND zonePos=2 cardId=SPELL2 player=1] error=NONE errorParam=",
         "target 0 entity=[entityName=我方 id=30 zone=PLAY zonePos=1 cardId=ALLY player=1] error=REQ_ENEMY_TARGET errorParam=")
    first, second = p.state.options[1:]
    assert first.legal and first.targets == [20]
    assert not second.legal and second.has_targets


def test_suboption_targets_do_not_leak_to_parent_or_siblings():
    p = game()
    feed(p, "DebugPrintOptions", "id=5",
         "option 1 type=POWER mainEntity=[entityName=抉择 id=10 zone=HAND zonePos=1 cardId=CHOOSE player=1] error=NONE errorParam=",
         "subOption 0 entity=[entityName=伤害 id=11 zone=SETASIDE zonePos=0 cardId=DAMAGE player=1] error=NONE errorParam=",
         "target 0 entity=[entityName=敌方 id=20 zone=PLAY zonePos=1 cardId=ENEMY player=2] error=NONE errorParam=",
         "subOption 1 entity=[entityName=抽牌 id=12 zone=SETASIDE zonePos=0 cardId=DRAW player=1] error=NONE errorParam=")
    option = p.state.options[0]
    assert option.targets == []
    assert option.subs[0].targets == [20]
    assert option.subs[1].targets == []


def test_titan_suboptions_keep_ability_identity_legality_and_receipt_indices():
    p = game()
    feed(p, "DebugPrintOptions", "id=52",
         "option 7 type=POWER mainEntity=[entityName=尤格 id=30 zone=PLAY zonePos=1 cardId=YOG_516 player=1] error=NONE errorParam=",
         "subOption 2 entity=[entityName=混沌统治 id=31 zone=SETASIDE zonePos=0 cardId=YOG_516t player=1] error=NONE errorParam=",
         "target 0 entity=[entityName=敌方 id=40 zone=PLAY zonePos=1 cardId=ENEMY player=2] error=NONE errorParam=",
         "target 1 entity=[entityName=我方 id=50 zone=PLAY zonePos=2 cardId=ALLY player=1] error=REQ_ENEMY_TARGET errorParam=",
         "subOption 5 entity=[entityName=诱引狂乱 id=32 zone=SETASIDE zonePos=0 cardId=YOG_516t2 player=1] error=REQ_EXHAUSTED errorParam=",
         "subOption 8 entity=[entityName=触须攒聚 id=33 zone=SETASIDE zonePos=0 cardId=YOG_516t3 player=1] error=NONE errorParam=")
    option = p.state.options[0]
    assert option.targets == []
    assert [(s.index, s.entity_id, s.legal, s.targets) for s in option.subs] == [
        (2, 31, True, [40]), (5, 32, False, []), (8, 33, True, [])]
    feed(p, "SendOption", "selectedOption=7 selectedSubOption=2 selectedTarget=40 selectedPosition=0")
    sent = p.state.last_sent_action
    assert (sent["source"], sent["sub_index"], sent["sub_entity"], sent["target"]) == (30, 2, 31, 40)


def test_new_options_replace_old_actions_and_send_invalidates():
    p = game()
    feed(p, "DebugPrintOptions", "id=2", "option 0 type=END_TURN mainEntity= error=INVALID errorParam=")
    first_version = p.state.options_version
    feed(p, "DebugPrintOptions", "id=3")
    assert p.state.options == []
    assert p.state.options_version > first_version
    feed(p, "SendOption", "selectedOption=0 selectedSubOption=-1 selectedTarget=0 selectedPosition=0")
    assert not p.state.options_valid


def test_enemy_illegal_options_never_overwrite_local_identity():
    p = game(local=1)
    feed(p, "DebugPrintOptions", "id=1",
         "option 1 type=POWER mainEntity=[entityName=随从 id=10 zone=HAND zonePos=1 cardId=MINION player=1] error=NONE errorParam=",
         "option 2 type=POWER mainEntity=[entityName=敌英雄 id=20 zone=PLAY zonePos=0 cardId=HERO_ENEMY player=2] error=REQ_YOUR_TURN errorParam=",
         "option 3 type=POWER mainEntity=[entityName=敌技能 id=21 zone=PLAY zonePos=0 cardId=POWER_ENEMY player=2] error=REQ_YOUR_TURN errorParam=")
    assert p.state.local_id == 1


def test_illegal_option_cannot_guess_identity():
    p = PowerParser()
    feed(p, "DebugPrintOptions", "id=1",
         "option 2 type=POWER mainEntity=[entityName=敌英雄 id=20 zone=PLAY zonePos=0 cardId=HERO_ENEMY player=2] error=REQ_YOUR_TURN errorParam=")
    assert p.state.local_id == 0


def test_local_player_two_choices_and_result():
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices", "id=1 Player=Enemy#5678 TaskList=1 ChoiceType=MULLIGAN CountMin=0 CountMax=3",
         "Entities[0]=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=11 zone=DECK zonePos=0 cardId= player=1]",
         "id=2 Player=Local#1234 TaskList=2 ChoiceType=MULLIGAN CountMin=0 CountMax=4",
         "Entities[0]=[entityName=测试随从 id=12 zone=HAND zonePos=1 cardId=TEST player=2]")
    assert p.state.local_id == 2
    assert p.state.local_choice().id == 2
    feed(p, "SendChoices", "id=2 ChoiceType=MULLIGAN")
    assert p.state.local_choice() is None
    power(p, "TAG_CHANGE Entity=Local#1234 tag=CURRENT_PLAYER value=1",
          "TAG_CHANGE Entity=Local#1234 tag=PLAYSTATE value=WON",
          "TAG_CHANGE Entity=GameEntity tag=STATE value=COMPLETE")
    assert p.state.my_turn
    assert p.state.result == "WON" and p.state.complete


def test_opponent_target_choice_of_our_minions_is_never_local_discover():
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         "id=6 Player=Enemy#5678 TaskList=340 ChoiceType=TARGET CountMin=1 CountMax=1",
         "Source=[entityName=滑行者巨怪 id=91 zone=PLAY zonePos=1 cardId=BE_204 player=1]",
         "Entities[0]=[entityName=无面狂热者 id=114 zone=PLAY zonePos=4 cardId=BE_013t5 player=2]",
         "Entities[1]=[entityName=滑行者巨怪 id=61 zone=PLAY zonePos=2 cardId=BE_204 player=2]",
         "Entities[2]=[entityName=湾鳍健身鱼人 id=62 zone=PLAY zonePos=1 cardId=VAC_531 player=2]")
    assert p.state.local_id == 2
    assert p.state.choices[6].kind == "TARGET"
    assert p.state.choices[6].entities == [114, 61, 62]
    assert p.state.local_choice() is None


@pytest.mark.parametrize("player", ["Enemy#5678", "Unmapped#9999"])
def test_named_other_player_cannot_be_overridden_by_candidate_ownership(player):
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         f"id=6 Player={player} TaskList=340 ChoiceType=GENERAL CountMin=1 CountMax=1",
         "Entities[0]=[entityName=候选 id=61 zone=SETASIDE zonePos=0 cardId=BE_204 player=2]")
    assert p.state.local_choice() is None


@pytest.mark.parametrize("player", ["Local#1234", "UNKNOWN HUMAN PLAYER", ""])
def test_target_choice_is_not_supported_by_card_choice_interface_even_when_local(player):
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         f"id=6 Player={player} TaskList=340 ChoiceType=TARGET CountMin=1 CountMax=1",
         "Entities[0]=[entityName=我方随从 id=61 zone=PLAY zonePos=2 cardId=BE_204 player=2]")
    assert p.state.local_choice() is None


@pytest.mark.parametrize("kind,zone", [("GENERAL", "SETASIDE"), ("MULLIGAN", "HAND")])
def test_unknown_chooser_fallback_requires_correct_kind_zone_and_complete_owner(kind, zone):
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         f"id=6 Player=UNKNOWN HUMAN PLAYER TaskList=340 ChoiceType={kind} CountMin=1 CountMax=1",
         f"Entities[0]=[entityName=候选 id=61 zone={zone} zonePos=1 cardId=BE_204 player=2]")
    assert p.state.local_choice().id == 6
    p.state.entity(61).tags["ZONE"] = "PLAY"
    assert p.state.local_choice() is None
    p.state.entity(61).tags["ZONE"] = zone
    p.state.entity(61).tags["CONTROLLER"] = "0"
    assert p.state.local_choice() is None


def test_known_local_general_choice_remains_available_during_opponent_target_choice():
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         "id=4 Player=Local#1234 TaskList=309 ChoiceType=GENERAL CountMin=1 CountMax=1",
         "Entities[0]=[entityName=克苏恩的仆从 id=110 zone=SETASIDE zonePos=0 cardId=BE_013t4 player=2]",
         "id=6 Player=Enemy#5678 TaskList=340 ChoiceType=TARGET CountMin=1 CountMax=1",
         "Entities[0]=[entityName=滑行者巨怪 id=61 zone=PLAY zonePos=2 cardId=BE_204 player=2]")
    assert p.state.local_choice().id == 4
    feed(p, "SendChoices", "id=4 ChoiceType=GENERAL")
    assert p.state.local_choice() is None


def test_reset_clears_options_choices_tags_and_mode():
    p = game()
    feed(p, "DebugPrintOptions", "id=4")
    feed(p, "DebugPrintEntityChoices", "id=1 Player=Local#1234 TaskList=1 ChoiceType=GENERAL CountMin=1 CountMax=1")
    old_number = p.state.game_number
    power(p, "CREATE_GAME")
    assert p.state.game_number == old_number + 1
    assert not p.state.options_valid and not p.state.choices
    assert p.state.local_id == 0 and p.state.game_type == "" and not p.state.complete


def test_game_mode_retains_casual_wild_distinction():
    p = game()
    feed(p, "DebugPrintGame", "GameType=GT_CASUAL", "FormatType=FT_WILD")
    assert p.state.game_type == "GT_CASUAL"
    assert p.state.format_type == "FT_WILD"
    feed(p, "DebugPrintGame", "GameType=GT_ARENA")
    assert p.state.game_type == "GT_ARENA"


def test_opponent_revealed_name_binds_player_tags():
    p = game()
    power(p, "TAG_CHANGE Entity=Enemy#5678 tag=CURRENT_PLAYER value=1",
          "TAG_CHANGE Entity=Enemy#5678 tag=RESOURCES value=5",
          "TAG_CHANGE Entity=Enemy#5678 tag=PLAYSTATE value=LOST")
    enemy = p.state.entity(p.state.players[2])
    assert enemy.num("CURRENT_PLAYER") == 1
    assert enemy.num("RESOURCES") == 5
    assert enemy.tags["PLAYSTATE"] == "LOST"


def test_unrecognized_nonplayer_name_is_not_assigned_to_opponent():
    p = game()
    power(p, "TAG_CHANGE Entity=未知实体 tag=ATK value=9")
    assert p.state.entity(3).num("ATK") == 0


def test_hidden_entity_leaves_visible_board():
    p = game()
    power(p, "FULL_ENTITY - Creating ID=10 CardID=TEST", "tag=CARDTYPE value=MINION",
          "tag=ZONE value=PLAY", "tag=CONTROLLER value=1",
          "HIDE_ENTITY - Entity=[entityName=测试随从 id=10 zone=PLAY zonePos=1 cardId=TEST player=1] tag=ZONE value=SETASIDE")
    assert p.state.group(1, "PLAY", "MINION") == []
    assert p.state.entity(10).zone == "SETASIDE"


def test_old_entity_description_cannot_undo_zone_change():
    p = game()
    power(p, "FULL_ENTITY - Creating ID=10 CardID=TEST", "tag=ZONE value=DECK", "tag=CONTROLLER value=1",
          "TAG_CHANGE Entity=[entityName=测试牌 id=10 zone=DECK zonePos=0 cardId=TEST player=1] tag=ZONE value=HAND",
          "TAG_CHANGE Entity=[entityName=测试牌 id=10 zone=DECK zonePos=0 cardId=TEST player=1] tag=ZONE_POSITION value=4",
          "TAG_CHANGE Entity=[entityName=测试牌 id=10 zone=DECK zonePos=0 cardId=TEST player=1] tag=COST value=2")
    assert p.state.entity(10).zone == "HAND"
    assert p.state.entity(10).num("ZONE_POSITION") == 4
    assert p.state.group(1, "HAND")[0].id == 10


def test_empty_tasklist_enemy_choice_does_not_pollute_our_mulligan():
    p = game(local=2)
    feed(p, "DebugPrintEntityChoices",
         "id=2 Player=Local#1234 TaskList=7 ChoiceType=MULLIGAN CountMin=0 CountMax=4",
         "Entities[0]=[entityName=我方牌 id=12 zone=HAND zonePos=1 cardId=TEST player=2]",
         "id=1 Player=Enemy#5678 TaskList= ChoiceType=MULLIGAN CountMin=0 CountMax=3",
         "Entities[0]=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=22 zone=DECK zonePos=0 cardId= player=1]")
    assert p.state.choices[2].entities == [12]
    assert p.state.choices[1].entities == [22]
    assert p.state.local_choice().id == 2


def test_unrecognized_choice_header_discards_following_entities():
    p = game()
    feed(p, "DebugPrintEntityChoices",
         "id=1 Player=Local#1234 TaskList=7 ChoiceType=MULLIGAN CountMin=0 CountMax=4",
         "Entities[0]=[entityName=我方牌 id=12 zone=HAND zonePos=1 cardId=TEST player=1]",
         "id=2 Player=Enemy#5678 NewProtocolField=unknown",
         "Entities[0]=[entityName=UNKNOWN ENTITY [cardType=INVALID] id=22 zone=DECK zonePos=0 cardId= player=2]")
    assert p.state.choices[1].entities == [12]


def test_transformed_identity_cannot_be_reverted_by_old_entity_snapshot():
    p = game()
    power(p, "FULL_ENTITY - Creating ID=10 CardID=OLD", "tag=ZONE value=HAND",
          "CHANGE_ENTITY - Updating Entity=[entityName=旧牌 id=10 zone=HAND zonePos=1 cardId=OLD player=1] CardID=NEW",
          "TAG_CHANGE Entity=[entityName=旧牌 id=10 zone=HAND zonePos=1 cardId=OLD player=1] tag=COST value=2")
    assert p.state.entity(10).card_id == "NEW"
    assert p.state.entity(10).name != "旧牌"
    feed(p, "DebugPrintOptions", "id=1",
         "option 1 type=POWER mainEntity=[entityName=新牌 id=10 zone=HAND zonePos=1 cardId=NEW player=1] error=NONE errorParam=")
    assert p.state.entity(10).name == "新牌"


def test_sendoption_records_actual_source_and_entity_target():
    p = game()
    feed(p, "DebugPrintOptions", "id=12",
         "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
         "option 7 type=POWER mainEntity=[entityName=真实点中的牌 id=42 zone=HAND zonePos=2 cardId=ACTUAL player=1] error=NONE errorParam=",
         "target 0 entity=[entityName=目标随从 id=99 zone=PLAY zonePos=1 cardId=TARGET player=2] error=NONE errorParam=")
    feed(p, "SendOption", "selectedOption=7 selectedSubOption=-1 selectedTarget=99 selectedPosition=3")
    actual = p.state.last_sent_action
    assert p.state.sent_action_version == 1
    assert actual["source"] == 42 and actual["target"] == 99
    assert actual["kind"] == "POWER" and actual["card_id"] == "ACTUAL"
    assert actual["index"] == 7 and actual["position"] == 3 and actual["matched"]
    assert actual["options_id"] == 12 and actual["options_version"] == 1
    assert not p.state.options_valid
    feed(p, "DebugPrintOptions", "id=13")
    assert p.state.last_sent_action == actual
    assert p.state.sent_action_version == 1


def test_sendoption_records_end_turn_and_choice_suboption():
    p = game()
    feed(p, "DebugPrintOptions", "id=1",
         "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
         "option 3 type=POWER mainEntity=[entityName=抉择牌 id=10 zone=HAND zonePos=1 cardId=CHOOSE player=1] error=NONE errorParam=",
         "subOption 2 entity=[entityName=选项 id=11 zone=SETASIDE zonePos=0 cardId=SUB player=1] error=NONE errorParam=")
    feed(p, "SendOption", "selectedOption=3 selectedSubOption=2 selectedTarget=0 selectedPosition=0")
    assert p.state.last_sent_action["source"] == 10
    assert p.state.last_sent_action["sub_index"] == 2
    assert p.state.last_sent_action["sub_entity"] == 11
    feed(p, "SendOption", "selectedOption=0 selectedSubOption=-1 selectedTarget=0 selectedPosition=0")
    assert p.state.sent_action_version == 2
    assert p.state.last_sent_action["kind"] == "END_TURN"
    assert p.state.last_sent_action["source"] == 0


def test_unknown_sent_option_is_explicitly_unmapped_and_reset_clears():
    p = game()
    feed(p, "SendOption", "selectedOption=77 selectedSubOption=-1 selectedTarget=88 selectedPosition=0")
    assert p.state.last_sent_action["matched"] is False
    assert p.state.last_sent_action["kind"] == "UNKNOWN"
    assert p.state.last_sent_action["target"] == 88
    power(p, "CREATE_GAME")
    assert p.state.last_sent_action == {} and p.state.sent_action_version == 0


def test_unnamed_enchantment_cannot_become_end_turn_source():
    p = game(local=2)
    power(p, "TAG_CHANGE Entity=[entityName= id=139 zone=PLAY zonePos=0 cardId=VAC_406e player=2] tag=2747 value=139")
    assert p.state.entity(139).card_id == "VAC_406e"
    assert p.state.entity(139).num("2747") == 139
    assert "" not in p.state.names
    assert p.ref("") == 0 and p.ref("   ") == 0
    # Empty protocol references stay empty even if a caller previously inserted
    # an invalid empty alias into the shared state.
    p.state.names[""] = 139
    feed(p, "DebugPrintOptions", "id=81",
         "option 0 type=END_TURN mainEntity= error=INVALID errorParam=")
    feed(p, "SendOption", "selectedOption=0 selectedSubOption=-1 selectedTarget=0 selectedPosition=0")
    assert p.state.last_sent_action["source"] == 0
    assert p.state.last_sent_action["kind"] == "END_TURN"
    assert p.state.last_sent_action["card_id"] == ""

