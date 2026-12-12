import pytest
from lushi.vision import Scene, TextBox


def box(text, x=.5, y=.5, score=.99):
    return TextBox(text, score, x, y)


def test_real_mode_captions_below_half_screen_are_recognized():
    scene = Scene([box("标准模式", .27, .57), box("狂野模式", .5, .58), box("休闲模式", .73, .59)])
    assert scene.kind == "mode_menu"


def test_deck_names_containing_format_words_are_not_mode_menu():
    scene = Scene([box("标准快攻", .27, .3), box("狂野慢速", .5, .3),
                   box("选择套牌", .4, .15), box("我的收藏", .4, .9)])
    assert scene.kind == "decks"


def test_deck_selection_requires_exact_name_and_correct_region():
    scene = Scene([box("快攻瞎2", .3, .3), box("快攻瞎", .7, .64), box("快攻瞎", .4, .5)])
    assert scene.find("快攻瞎", exact=True, x_max=.58) == (.4, .5)
    assert scene.find("快攻瞎", exact=True, x_min=.61) == (.7, .64)


def test_low_confidence_buttons_cannot_trigger_click():
    scene = Scene([box("开始", .7, .8, score=.3)])
    assert scene.find("开始") is None


@pytest.mark.parametrize("words,expected", [
    (["寻找对手"], "matching"),
    (["传统对战", "酒馆战棋"], "unknown"),  # Same point is not a vertical button stack.
    (["胜利", "点击继续"], "result"),
    (["连接已中断", "开始"], "disconnected"),
    (["点击开始", "请求巴超时文", "启动炉石传说》"], "disconnected"),
    (["操作超时", "等待对手"], "unknown"),
    (["选择起始手牌"], "mulligan"),
    (["普通不相关文本"], "unknown"),
])
def test_scene_classification(words, expected):
    assert Scene([box(text) for text in words]).kind == expected


def test_matching_error_modal_takes_precedence_over_visible_deck_page():
    scene = Scene([box("选择套牌", .4, .15), box("我的收藏", .4, .9), box("开始", .7, .8),
                   box("开启对战时发生错误，请等待几分钟后重试", .5, .45), box("确定", .5, .6)])
    assert scene.kind == "match_error"


def test_matchmaking_overlay_takes_precedence_over_visible_deck_page():
    scene = Scene([box("选择套牌", .4, .15), box("我的收藏", .4, .9), box("开始", .7, .8),
                   box("搜寻对手", .5, .45)])
    assert scene.kind == "matching"
