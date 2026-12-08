"""HSGuru past_3_days Legend snapshot, collected through the Manacost public mirror.

Rates describe an archetype. A representative deck has its own source and date.
Printed game text is resolved by dbfId against the bundled HearthstoneJSON file.
See docs/hsguru-20261201.md for sample selection, dates, and source endpoints.
"""
from dataclasses import dataclass
from datetime import date

STUDY_DAY = date(2026, 12, 1)
META_CHECKED_UTC = "2026-12-01T11:00:02Z"


@dataclass(frozen=True)
class LadderEntry:
    format: str
    hero: str
    archetype: str
    family: str
    name: str
    style: str
    signals: str
    openers: str
    pairs: tuple[tuple[str, tuple[str, ...]], ...]
    toss: str
    engines: str
    plan: str
    games: int
    winrate: float
    top_legend: tuple[float, int] | None  # (win rate %, games), minimum 100
    deck_id: int
    code: str
    list_scope: str
    listed_at: str
    matchups: tuple[tuple[str, float, int], ...]  # (opposing archetype, win rate %, games)
    mulligan_at: str | None
    opening_impact: tuple[tuple[str, float, int], ...]  # (card ID, observed impact in points, sample size)

    @property
    def source(self):
        return f"https://www.hsguru.com/deck/{self.deck_id}"


ENTRIES = (
    LadderEntry(
        format="FT_STANDARD", hero="DEATHKNIGHT", archetype="Blood DK",
        family="blood-dk", name="鲜血死亡骑士", style="control",
        signals="BE_285 BE_287 BE_283", openers="BE_285 BE_298 EDR_814",
        pairs=(('CATA_780', ('BE_285', 'EDR_814')),), toss="", engines="EDR_810",
        plan="用吸血随从先挡小怪。鲜血邪魔消耗最多四份残骸，会伤到双方其他随从，先用能攻击的己方随从交换。对任务牧要尽早施压，清场本身挡不住任务奖励。",
        games=7637, winrate=51.3, top_legend=(53.6, 506), deck_id=43313691,
        code="AAECAfHhBAqWggfDgweCmAfSrgeosQeb1AeE6Ael+ge3gAiLhggKh/YE0Z4G/fwGgf0GupUH0MUHi/oH2/oH+/sHvYwIAAA=",
        list_scope="直播记录 · 最高传说 168", listed_at="2026-11-30T03:01:25+00:00",
        matchups=(('Quest Priest', 29.8, 3581), ('Dragon Warrior', 69.9, 133)),
        mulligan_at='2026-12-01T04:25:02.743726+00:00', opening_impact=(('CATA_780', 3.0, 2660), ('BE_285', 2.7, 3170)),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="DEMONHUNTER", archetype="Void C'Thun DH",
        family="void-cthun-dh", name="虚空克苏恩瞎", style="midrange",
        signals="JAIL_719 BE_014 BE_771", openers="CATA_528 EDR_840 JAIL_719",
        pairs=(('FIR_902', ('CATA_528', 'TLC_249')),), toss="", engines="",
        plan="前期用咒符和魔种续场。燃薪咒符在下回合开始才分配伤害，对元素萨铺场时先处理能成长的随从。克苏恩和触须刺鞭留作终结资源。",
        games=15701, winrate=54.1, top_legend=(52.4, 2280), deck_id=43328933,
        code="AAECAea5AwaYoASongbDgweD2gen9wfziQgM4fgF0J4G3v8GqocHtpcHzpsHm7AHlb8Ht+EH1+kHvoEI+4kIAAA=",
        list_scope="直播记录 · 最高传说 3470", listed_at="2026-11-30T08:52:32+00:00",
        matchups=(('Zee Shaman', 42.4, 4286), ('Deathrattle Druid', 78.9, 313)),
        mulligan_at='2026-11-30T12:25:03.269887+00:00', opening_impact=(('JAIL_719', 3.7, 3389),),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="DRUID", archetype="Chef Druid",
        family="chef-druid", name="主厨德", style="tempo",
        signals="JAIL_860 JAIL_507 BE_208", openers="EDR_849 CATA_130 BE_208",
        pairs=(('BE_855', ('BE_208',)),), toss="", engines="EDR_849 CATA_130",
        plan="先下迅猛龙，再铺其他随从。型如泰坦能强化手中野兽，始生怪熊会把自身攻击力给英雄。主厨生效后再打致命配方，面对任务牧用场攻逼对方先解牌。",
        games=7107, winrate=52.5, top_legend=(48.5, 497), deck_id=43467437,
        code="AAECAZICAt3YB6f3Bw71gQfXlwfIrgeqrwfWwAffwAep2Af92QfK5wf87gfl9gep+AeggQicgggAAA==",
        list_scope="直播记录 · 最高传说 371", listed_at="2026-12-01T13:06:11+00:00",
        matchups=(('Quest Priest', 39.5, 1185), ('Mill Rogue', 78.8, 307)),
        mulligan_at='2026-11-30T15:25:03.136609+00:00', opening_impact=(('BE_208', 4.8, 2796),),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="HUNTER", archetype="N'Zoth Mech Hunter",
        family="nzoth-mech-hunter", name="恩佐斯机械猎", style="tempo",
        signals="BE_553 BE_552 BE_550", openers="BE_207 BE_553 JAIL_878",
        pairs=(('TIME_609t2', ('BE_207', 'JAIL_878')),), toss="", engines="",
        plan="用亡语随从过渡并给恩佐斯减费。保留一台机械能让轰炸重复，坦克战团则需要空位。对尤格战避免一回合交光手牌，保留清场后的第二波。",
        games=2632, winrate=49.1, top_legend=(40.8, 103), deck_id=43612126,
        code="AAECAR8Gw4MHmacHmqcHm6cHhesHgPYHDNCeBseHB9eXB86bB+6fB9faB9vaB5z2B532B572B+75B6SBCAAA",
        list_scope="直播记录 · 最高传说 385", listed_at="2026-11-30T07:41:37+00:00",
        matchups=(('Yogg Warrior', 26.1, 287), ('Handlock', 63.5, 197)),
        mulligan_at='2026-11-30T20:25:02.582884+00:00', opening_impact=(('TIME_609t2', 2.6, 498),),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="MAGE", archetype="Burn Mage",
        family="burn-mage", name="直伤法", style="burn",
        signals="JAIL_312 CATA_458 CATA_452", openers="END_022 JAIL_312 CATA_485",
        pairs=(('TLC_364', ('JAIL_312',)),), toss="", engines="CATA_EVENT_401",
        plan="私藏魔杖先生成飞弹，再用时空之门的故事减费。对高护甲战士分开计算指定伤害和随机飞弹，先用场攻缩小随机分摊的范围。",
        games=9677, winrate=52.5, top_legend=(51.7, 1674), deck_id=43464889,
        code="AAECAf0EApegBIi+Bw6yhwezhwf5mwfopQfWsgfWvAeSxAesxgeqyQed2QeT2gf79QeJ9ge/jAgAAA==",
        list_scope="直播记录 · 最高传说 114", listed_at="2026-11-29T14:55:19+00:00",
        matchups=(('Yogg Warrior', 36.4, 1199), ('Mill Rogue', 71.1, 446)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="PALADIN", archetype="Holy Paladin",
        family="holy-paladin", name="神圣骑", style="control",
        signals="BE_146 BE_143 BE_183", openers="END_011 MEND_802",
        pairs=(('EDR_856', ('END_011', 'MEND_802')),), toss="", engines="",
        plan="已有随从能安全交换时先攻击，再用生而平等配奉献。誓缚光环排在要触发它的神圣法术之前，为圣盾士兵留位。对铺场先算本回合能否解场。",
        games=5459, winrate=52.7, top_legend=(46.5, 243), deck_id=42646511,
        code="AAECAZ8FBLSBB8ODB5f6B8OLCA2cnwTunwSF/gXP/gbI/wbLqQfErge+sgfmxQfx8Aev9gfx/AeygAgAAA==",
        list_scope="直播记录 · 最高传说 348", listed_at="2026-11-29T17:48:46+00:00",
        matchups=(),
        mulligan_at='2026-12-01T11:25:02.559927+00:00', opening_impact=(('EDR_856', 4.7, 896), ('END_011', 4.7, 2107), ('BE_143', 2.8, 950)),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="PRIEST", archetype="Quest Priest",
        family="quest-priest", name="神圣暗影任务牧", style="value",
        signals="TLC_817 BE_221 JAIL_912", openers="TLC_817 BE_221 DINO_426",
        pairs=(('JAIL_912', ('TLC_817',)),), toss="", engines="",
        plan="先挂寻求平衡。古言术：预交给下一张暗影法术重复抽牌减费。对抢血卡组先保障血线，再推进缺少的法术派系，已死亡语决定不死徒刑的收益。",
        games=18664, winrate=53.0, top_legend=(51.4, 991), deck_id=43380744,
        code="AAECAa0GBKiWB9zgB4XrB+T6Bw3FlAfkngfSrwebvweyxQevyQeT3wew3wfV4AfZ4Af04Afo8Qfh+gcAAA==",
        list_scope="直播记录 · 最高传说 90", listed_at="2026-12-01T06:18:55+00:00",
        matchups=(('Handlock', 31.3, 994), ('Quest Warrior', 70.8, 439)),
        mulligan_at='2026-11-29T19:25:02.532170+00:00', opening_impact=(('JAIL_912', 5.8, 5430), ('BE_221', 3.0, 6135), ('CATA_308', 2.9, 4754)),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="ROGUE", archetype="AYAYA Rogue",
        family="ayaya-rogue", name="艾雅幸运币贼", style="value",
        signals="JAIL_504 JAIL_503 JAIL_720", openers="JAIL_504 JAIL_720 TIME_875t1",
        pairs=(('TLC_515', ('JAIL_720',)),), toss="", engines="",
        plan="手中幸运币先给链镖减费，避免提前花币把武器涨回原价。面对铺场术可留刀扇处理小怪。用眼线变牌时保留艾雅和关键武器。",
        games=21275, winrate=51.0, top_legend=(50.8, 2047), deck_id=42559785,
        code="AAECAaIHCMODB4aoB4eoB4ioB+WvB6XYB4jZB8OLCAv3nwTZogaQgwfBlwfHrge0wQfFwQfVxQek2AeR2QeN2gcAAA==",
        list_scope="直播记录 · 最高传说 37", listed_at="2026-12-01T02:19:28+00:00",
        matchups=(('Zoolock', 32.0, 259), ('Quest Warrior', 70.8, 456)),
        mulligan_at='2026-12-01T04:25:02.743279+00:00', opening_impact=(('JAIL_504', 9.9, 5713), ('TIME_875t1', 4.2, 5355)),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="SHAMAN", archetype="Zee Shaman",
        family="zee-shaman", name="兹伊铺场萨", style="tempo",
        signals="JAIL_800 JAIL_850 CORE_WC_042", openers="CORE_WC_042 CORE_UNG_809 CATA_565",
        pairs=(('JAIL_850', ('CATA_565', 'CORE_UNG_809')),), toss="", engines="CORE_WC_042 JAIL_850",
        plan="让哀嚎蒸汽先于其他元素入场。玛维会让后续打出的随从休眠，急需嘲讽时先下挡刀随从。对任务牧分两波施压，主动处理返场资源。",
        games=8876, winrate=54.8, top_legend=(50.7, 635), deck_id=43415928,
        code="AAECAaoICM6eBsODB9eXB/SqB4LUB9DbB4jdB8XwBwvt5gbgnQeYrAftrAexsAePvgfJwAfI5Qfm/Qe3/gfA/wcAAA==",
        list_scope="直播记录 · 最高传说 7766", listed_at="2026-11-29T01:23:16+00:00",
        matchups=(('Quest Priest', 37.3, 4465), ('Deathrattle Druid', 74.4, 555)),
        mulligan_at='2026-11-30T08:25:02.306081+00:00', opening_impact=(('JAIL_850', 4.2, 1860), ('CATA_565', 3.3, 3919)),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="WARLOCK", archetype="Harold Warlock",
        family="harold-warlock", name="兆示手牌术", style="control",
        signals="JAIL_509 JAIL_511 CATA_497", openers="CATA_725 CORE_ICC_055 BE_EVENT_103",
        pairs=(('JAIL_513', ('CATA_725',)),), toss="", engines="",
        plan="用吸取灵魂稳住生命，保留手牌给孤守晶塔。场上要给恶魔留位；只有一个可攻击目标时才规划确定的交换。对手已铺场时留地狱烈焰并计算自己的生命。",
        games=1570, winrate=53.2, top_legend=(51.4, 284), deck_id=43591740,
        code="AAECAf0GBtGeBtC/B5vUB63ZB9vgB8OLCAyPnwTnoATTngaEmQeTvgfYvgfgvgex2Qe32QeN3Aea9gfp+QcAAA==",
        list_scope="直播记录 · 最高传说 54", listed_at="2026-11-28T19:17:11+00:00",
        matchups=(),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="WARRIOR", archetype="Yogg Warrior",
        family="yogg-warrior", name="尤格火炮战", style="tempo",
        signals="CAP_107 CAP_106 BE_561", openers="CAP_107 BE_558 BE_572",
        pairs=(('CORE_REV_990', ('BE_572', 'FIR_929')),), toss="", engines="CAP_106",
        plan="用护甲加强起源熔炉的魔像，火炮长交给船长放大。铺鸭子和火炮手前给衍生物留位。先完成有收益的攻击，再交会直接结束回合的尤格。",
        games=9219, winrate=56.2, top_legend=(53.7, 694), deck_id=43129527,
        code="AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA",
        list_scope="直播记录 · 最高传说 2032", listed_at="2026-11-30T23:22:02+00:00",
        matchups=(("Lo'Gosh Warrior", 30.8, 107), ('Yogg Warlock', 76.4, 191)),
        mulligan_at='2026-11-30T07:25:01.963261+00:00', opening_impact=(('BE_558', 2.8, 3479),),
    ),
    LadderEntry(
        format="FT_STANDARD", hero="PALADIN", archetype="Pure Paladin",
        family="pure-paladin", name="纯净骑（HSGuru）", style="midrange",
        signals="JAIL_327 JAIL_035 JAIL_397", openers="JAIL_327 JAIL_035 END_011",
        pairs=(('CATA_479', ('END_011', 'JAIL_035')),), toss="", engines="CATA_473",
        plan="慢速对局用援军光环持续招募，面对能立即致命的场攻先铺警戒哨卫。时间流具象要有已生效的光环；瓦玛按双方随从的职业清场。本表指挥官储备为血色斗士。",
        games=2524, winrate=51.4, top_legend=None, deck_id=42959568,
        code="AAECAZ8FCLSBB7iyB+XBB5bUB53dB9fiB5f6B7KACAucnwTunwTP/gbLqQfErge+sgeDwgfc1QeZ3Qfx8Aev9gcAAQGa3Qed3QcAAA==",
        list_scope="直播记录 · 最高传说 4852", listed_at="2026-11-30T03:38:57+00:00",
        matchups=(),
        mulligan_at='2026-11-30T18:25:02.356222+00:00', opening_impact=(('JAIL_327', 5.5, 640), ('JAIL_035', 3.1, 723), ('CATA_473', 3.0, 145), ('JAIL_516', 2.9, 290), ('EDR_259', 2.5, 130), ('CATA_479', 2.3, 794)),
    ),
    LadderEntry(
        format="FT_WILD", hero="DEATHKNIGHT", archetype="XL HL Rainbow DK",
        family="rainbow-dk", name="王子宇宙彩虹死亡骑士", style="control",
        signals="TTN_850 JAIL_443 TOY_823", openers="LEG_RLK_715 DEEP_017 WW_331",
        pairs=(('JAM_006', ('SC_000', 'DEEP_017')),), toss="", engines="",
        plan="靠廉价随从和吸血控场，用海拉与疾疫对付慢速对手。活体疫病打脸改洗疾疫，先计算其他真实伤害；脏鼠应配合当回合可用的解牌。",
        games=481, winrate=52.4, top_legend=(47.3, 110), deck_id=43045779,
        code="AAEBAfHhBCj6DsMW/KMD5bAEx7IEuNkE8OMEl+8Ek4EFnqoF/cQF5uQFrekFyPgFk/sF1oAGhY4G/5cG0J4GkqAGr6gGubEGu7EG/7oGpMAGlssGus4Gn/EGzvEGpPQGr/QGqPcGgf0GupUH9KoH0q4Hr9oHs9oHndsHvYwIAAABA8CPA/3EBdaABv3EBaT0Bv3EBQAA",
        list_scope="补丁牌表 · patch_37.0.2 · all", listed_at="2026-11-30T23:56:26.664311+00:00",
        matchups=(),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="DEMONHUNTER", archetype="Token DH",
        family="token-dh", name="铺场任务瞎", style="tempo",
        signals="BT_427 CATA_526 SW_039", openers="SW_039 SC_000 VAC_933",
        pairs=(('BT_427', ('SC_000', 'SC_010')),), toss="", engines="",
        plan="先完成能获利的交换，再按本回合已死友方随从数打灵魂盛宴。对野猪术主动压血；对暗牧先交换，避免自己失去抢血竞速。",
        games=1121, winrate=54.2, top_legend=(54.7, 444), deck_id=43201652,
        code="AAEBAea5Awz39gOl4gTu7QTungbEuAb8wAaq6gbj8QaKqgeSqgeTqgfisQcJqbwD8skDlc0DztID9fYDnJoGn/EGkr8Hk+gHAAA=",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('Shadow Priest', 44.3, 230), ('Boarlock', 77.4, 159)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="DRUID", archetype="Miracle Druid",
        family="miracle-druid", name="奇迹德", style="burn",
        signals="VAC_519 JAIL_718 TID_001", openers="TIME_701 AV_295 TSC_654",
        pairs=(('TID_001', ('BT_724', 'VAC_428')),), toss="", engines="JAIL_718",
        plan="围绕拍卖师连续施法，月光射线分两次结算法强。用冰冻争取启动回合；慢速对手能打断手牌时，优先形成实际可支付的伤害序列。",
        games=1355, winrate=53.1, top_legend=(49.2, 327), deck_id=40854703,
        code="AAEBAZICAv2NBqW7Bg7TA4/2AuC+A/DUA66fBLClBK7ABNXSBIHUBIDKBpD0BpX0BqqvB4LaBwAA",
        list_scope="直播记录 · 最高传说 9", listed_at="2026-11-29T11:25:02+00:00",
        matchups=(('XL Highlander Warlock', 30.8, 156), ('Boarlock', 74.3, 191)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="HUNTER", archetype="XL Highlander Hunter",
        family="highlander-hunter", name="王子宇宙猎", style="midrange",
        signals="WON_025 WW_815 JAIL_831", openers="JAM_001 WW_331 CORE_BAR_801",
        pairs=(('WC_007', ('WON_025',)),), toss="", engines="TTN_078",
        plan="前期用奥秘和低费随从争场。敌方有多个大随从时给恐鳞剧毒，回合结束才结算；面对单体厚随从留杰弗里斯或其他实有解牌。",
        games=492, winrate=51.4, top_legend=(49.6, 125), deck_id=43504990,
        code="AAEBAR8o+g7AjwP8owP21gP36APm7gOU/APbkQTHsgSNtQTM5ATQ5ASX7wSwkwWnpAX9xAXo6AWt6QXf7QWX9gXI9gXI+AWFjgbLjgbUjgbQngbRngaToQaUoQbxpQbcuAaF4gbi4wbR5QbH9QavkgeZpweapwebpweu2AcAAAEGgAf9xAW0hgOu2AfTgASu2AeV4gb9xAWq6gb9xAWbxQeu2AcAAA==",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('XL Highlander Warlock', 40.3, 129),),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="MAGE", archetype="XL HL Exodia Mage",
        family="exodia-mage", name="王子宇宙组合技法", style="value",
        signals="AT_008 TLC_460 ETC_206", openers="TLC_460 CATA_484 ULD_726",
        pairs=(('SCH_235', ('CATA_484', 'TLC_460')),), toss="", engines="",
        plan="先挂发现任务，再用雕文、符文宝珠推进。顶不住场攻时用群冻或寒冰屏障争回合，慢速对局留卡位给额外发现和终结组件。",
        games=2328, winrate=52.9, top_legend=(51.3, 398), deck_id=41988153,
        code="AAEBAf0EKMAB8BPDFpjEAvyjA/SrA+iwA+DMA/bWA53uA7jZBMreBLztBJfvBJCWBaqYBeDDBf3EBdH4Bdj+BYOVBtaYBtGeBrGgBsigBrSnBq+oBsK+BoW/BsvQBvDlBu/8BsODB9uXB6ebB4bEB6TZB5PaB5TbB4bgBwAAAQPCpQX9xAX4mwb9xAXqrAf9xAUAAA==",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('Boarlock', 39.4, 282), ("N'Zoth Rogue", 71.5, 130)),
        mulligan_at='2026-11-29T19:25:02.529888+00:00', opening_impact=(('SCH_235', 7.0, 192), ('TTN_478', 4.4, 147), ('REV_018', 4.3, 101), ('CATA_484', 3.9, 267), ('MAW_006', 3.6, 177), ('EX1_295', 3.3, 190), ('BAR_748', 2.9, 158), ('VAC_304', 2.5, 145), ('ETC_532', 2.0, 143)),
    ),
    LadderEntry(
        format="FT_WILD", hero="PALADIN", archetype="CtA Paladin",
        family="cta-paladin", name="战斗号角骑（HSGuru）", style="tempo",
        signals="LOOT_093 FP1_017 YOP_031", openers="LOOT_093 AV_137 CORE_ICC_038",
        pairs=(('WW_051', ('WW_336',)),), toss="", engines="FP1_017",
        plan="用蛛网领主拖慢战吼，战斗号角按牌库里的低费随从和场上空位招募。十字军光环在攻击前挂，决战召唤双方随从时检查能否用棱彩光束返场。",
        games=111, winrate=72.1, top_legend=None, deck_id=38720074,
        code="AAEBAZ8FBowBwP0ChJYFzpwGprMGg8IHDIgO+NICg94DkeQDzusDyaAE4aQEwcQFhY4GmY4G9ZUGmvwHAAA=",
        list_scope="补丁牌表 · patch_37.0.2 · all", listed_at="2026-11-30T23:55:29.524412+00:00",
        matchups=(),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="PRIEST", archetype="Shadow Priest",
        family="shadow-priest", name="暗牧", style="burn",
        signals="SW_448 SW_446 VAC_419", openers="WW_331 SW_012 SW_446",
        pairs=(('GDB_310', ('SW_012', 'WW_331')),), toss="", engines="SW_446 TOY_381",
        plan="先用低费随从抢血，按双方剩余生命决定何时用针灸。虚触侍从会同时放大双方英雄承伤，对镜像保留足够血量；有目标可击杀时再打精神灼烧。",
        games=5295, winrate=56.1, top_legend=(52.0, 729), deck_id=43630517,
        code="AAEBAa0GBNfOA6P3A7v3A6SdBg2hBPTxA633A6fkBN2kBYWOBtCeBsShBsSoBtXBBuTqBuH6B+T6BwAA",
        list_scope="直播记录 · 最高传说 19", listed_at="2026-12-01T12:11:27+00:00",
        matchups=(('XL Shadow Priest', 27.3, 198), ('XL Deios Druid', 77.2, 276)),
        mulligan_at='2026-11-29T19:25:02.531564+00:00', opening_impact=(('WW_331', 3.6, 1570), ('GDB_310', 2.6, 1085)),
    ),
    LadderEntry(
        format="FT_WILD", hero="ROGUE", archetype="N'Zoth Rogue",
        family="nzoth-rogue", name="恩佐斯亡语贼", style="midrange",
        signals="RLK_217 SW_405 REV_015", openers="SW_405 TSC_916 DED_004",
        pairs=(('REV_939', ('TSC_916', 'DED_004')),), toss="", engines="",
        plan="用简略情报定向找低费亡语，牌库中仍有幻术师时收益最高。留锯齿骨刺给能击杀的目标再减费；打宇宙法时留一波亡语避免被整体变形。",
        games=1837, winrate=55.8, top_legend=(50.1, 439), deck_id=43534509,
        code="AAEBAaIHCK+RA4/OA6H0A72ABKGTBZqzB4jZB4XrBwv1uwLT8wORnwT3nwS3swT13QTL7QS/9wXIlAbBlweD1QcAAA==",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('XL HL Exodia Mage', 28.5, 130), ('Lynessa Libram Paladin', 77.5, 102)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="SHAMAN", archetype="XL HL Shudder Shaman",
        family="shudder-shaman", name="王子宇宙沙德沃克萨", style="control",
        signals="GIL_820 LOOT_358 SW_115", openers="MIS_307 CFM_696 WC_005",
        pairs=(('NX2_009', ('MIS_307',)),), toss="", engines="SW_115 TTN_924",
        plan="衰变可绕开亡语，面对野猪尽量在其死亡前变形。用已打出的战吼安排鹦鹉和沙德沃克。面对暗牧留前期互动，回手前检查场面和手牌空间。",
        games=1385, winrate=54.9, top_legend=(52.9, 204), deck_id=43494206,
        code="AAEBAaoIKPoOvBTDFva9AqvnAu/3AvyjA8O2A4/OA/bWA+PuA6bvA4b6A9OABLmRBOWwBMeyBOnZBJfvBOmjBf3EBeXkBa3pBY31Bcj4BfmMBp+eBtCeBtGeBuihBp2iBsekBqelBq+oBuupBqTABtDABtHQBq3hBvSqBwAAAQbAjwP9xAXpowX9xAWvjQb9xAX1swbHpAb3swbHpAbu3gbHpAYAAA==",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('Boarlock', 32.4, 139), ('Shadow Priest', 62.7, 169)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="WARLOCK", archetype="Boarlock",
        family="boarlock", name="艾尔文野猪术", style="value",
        signals="SW_075 UNG_830 LOOT_017", openers="SW_075 WW_092 EDR_485",
        pairs=(('LOOT_017', ('SW_075', 'GVG_076')),), toss="", engines="",
        plan="这一版装备符文剑需要十只己方野猪死亡。主动牺牲优先野猪或已完成任务的亡语随从，面对铺场瞎先处理致命场攻，规划弃牌时区分弃牌收益和组件。",
        games=6030, winrate=54.4, top_legend=(52.1, 701), deck_id=43080726,
        code="AAEBAf0GBOfLAt+CB9LgB4XrBw38D43HAvjQArW5A9P5A7i4BdP6BYSeBvahBvejBpWzBoSZB9a+BwAA",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(('Token DH', 22.6, 159), ('Thief Priest', 74.9, 227)),
        mulligan_at=None, opening_impact=(),
    ),
    LadderEntry(
        format="FT_WILD", hero="WARRIOR", archetype="Pirate Warrior",
        family="pirate-warrior", name="火炮海盗战", style="tempo",
        signals="CFM_637 DRG_056 CAP_104", openers="CAP_107 CS3_008 TOY_518",
        pairs=(('DRG_056', ('CAP_107', 'CS3_008', 'TOY_518')),), toss="CFM_637", engines="TOY_518 CAP_104 CAP_106",
        plan="先打其他海盗，让空降歹徒从手中免费进场，保留拉帕奇斯和火炮手的空位。攻击前先下能强化海盗的随从，对清场职业留一轮补场。",
        games=2954, winrate=54.0, top_legend=(49.8, 249), deck_id=42241702,
        code="AAEBAQcGkbwCwLkDlaoF69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA",
        list_scope="补丁牌表 · patch_37.0.2 · legend", listed_at="2026-11-30T23:54:04.730446+00:00",
        matchups=(),
        mulligan_at='2026-11-29T09:25:02.268490+00:00', opening_impact=(('REV_332', 5.0, 248), ('DRG_056', 2.7, 1210)),
    ),
)
