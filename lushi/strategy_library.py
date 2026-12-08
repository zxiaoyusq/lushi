"""Patch-scoped constructed guides and class-specific Arena curve targets.

Each dated constructed sample keeps its source and format. Opening decisions,
play lines and Arena targets are local analysis. See docs/strategy-library.md.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from .cards import Cards, decode_deck
from .config import DECK_FORMATS
from .ladder_snapshot import ENTRIES, STUDY_DAY, LadderEntry


PATCH = "37.0.3"
DATA_VERSION = 37003
REVIEWED = STUDY_DAY.isoformat()
AVAILABLE_FROM = date(2026, 11, 20)  # #362 was available in China by this date.
REVIEW_THROUGH = date(2026, 11, 28)
POLICY_REVISION = "2026-12-01.2"
REPORT = "https://www.vicioussyndicate.com/vs-data-reaper-report-362/"
CLASS_NAMES = {
    "DEATHKNIGHT": "死亡骑士", "DEMONHUNTER": "恶魔猎手", "DRUID": "德鲁伊",
    "HUNTER": "猎人", "MAGE": "法师", "PALADIN": "圣骑士", "PRIEST": "牧师",
    "ROGUE": "潜行者", "SHAMAN": "萨满祭司", "WARLOCK": "术士", "WARRIOR": "战士",
}
STYLE_NAMES = {"tempo": "抢场施压", "midrange": "场面交换", "burn": "直伤终结",
               "control": "防守控场", "ramp": "跳费过渡", "value": "资源与任务"}


def snapshot_applies(data_version, day):
    # The same BattleNet Data value was present before the server-side 37.0.3
    # hotfix. It is a compatibility marker, not proof of the server rules.
    return data_version == DATA_VERSION and day is not None and (
        AVAILABLE_FROM <= day <= REVIEW_THROUGH or day == STUDY_DAY)


def ladder_applies(data_version, day):
    # The CN 37.2 rollout is on Dec 2. Retain both vintages for dated replays.
    return data_version == DATA_VERSION and day == STUDY_DAY


def ladder_cards_apply(data_version, day):
    # A rolling win-rate sample ages even while the local card build stays
    # installed. Verified card interactions remain usable on that same build.
    return data_version == DATA_VERSION and day is not None and day >= STUDY_DAY


@dataclass(frozen=True)
class DeckGuide:
    key: str
    hero: str
    name: str
    style: str
    signatures: str
    openers: str
    plan: str
    code: str = ""
    reference: str | None = None
    study: LadderEntry | None = None

    @property
    def family(self):
        return self.study.family if self.study else FIELD_FAMILIES.get(self.key, self.key)

    @property
    def source(self):
        if self.reference is not None:
            return self.reference
        return f"https://www.vicioussyndicate.com/decks/{self.key}/" if self.code else ""


@dataclass(frozen=True)
class DeckMatch:
    """Confirmed engine cards and copy-weighted differences from one reference."""
    guide: DeckGuide
    total: int
    overlap: int
    core_cards: tuple[str, ...]
    missing: tuple[tuple[str, int], ...]
    added: tuple[tuple[str, int], ...]
    main_exact: bool
    sideboard_exact: bool

    @property
    def exact(self):
        return self.main_exact and self.sideboard_exact

    @property
    def sideboard_changed(self):
        return not self.sideboard_exact


STANDARD_GUIDES = (
    DeckGuide("yogg-hybrid-warrior", "WARRIOR", "尤格混合战", "tempo",
              "CAP_107 CAP_106", "CAP_107 FIR_929 BE_572",
              "火炮长和活体烈焰先争场。场面能持续输出时压血，用护甲配合起源熔炉。",
              "AAECAQcG69YHstgHq+AH3fEHj/cHw4sIDOPmBqWFB8eHB+iHB5XCB5vCB5zCB6ngB/vgB5L3B5v3B4f8BwAA"),
    DeckGuide("yogg-control-warrior-3", "WARRIOR", "尤格控制战", "control",
              "TIME_850 CATA_581", "BE_572 FIR_929 CORE_EX1_606",
              "前期用嘲讽、护甲和低费解牌拆攻势，保留范围解处理第二波铺场。",
              "AAECAQcIw4MHm6UHnaUHnqUHstgH3fEHj/cHw4sIC4agBI7UBMeHB/yvB4+xB9CyB7DBB5zCB5L3B5v3B4f8BwAA"),
    DeckGuide("ghuun-blood-death-knight", "DEATHKNIGHT", "戈霍恩三血死亡骑士", "control",
              "BE_287 BE_285", "BE_285 BE_298 JAIL_460",
              "拼接骑士抢回生命和场面，留出回合给戈霍恩。亚煞极的免疫以客户端生效状态为准。",
              "AAECAfHhBAbDgwfSrgeosQel+ge3gAiLhggMh/YE/fwGgf0GloIHk5UHupUH0MUHhOgHi/oH2/oH+/sHvYwIAAA="),
    DeckGuide("irida-cthun-demon-hunter-2", "DEMONHUNTER", "克苏恩伊莉达瞎", "midrange",
              "BE_013 JAIL_719", "CATA_528 TLC_249 EDR_840",
              "海洋咒符和魔种承接前期，配合伊莉达续航，再用克苏恩收尾。",
              "AAECAea5AwSongbDgweD2gfziQgN4fgF0J4G3v8G/oMHqocHtpcHzpsHm7AHlb8Ht+EH1+kHvoEI+4kIAAA="),
    DeckGuide("yogg-merithra-druid", "DRUID", "麦琳瑟拉跳费德", "ramp",
              "CATA_140 CATA_131", "CATA_131 END_011 TIME_702",
              "早点把费伍德树人握在手中，利用加速光环衔接龙。起手优先加速与过渡牌。",
              "AAECAZICDKn1BqGBB4iDB5KDB8ODB6+HB6yIB4KYB+DAB+LAB+XEB8OLCAmunwSqrwesrwfosQe+sgeEvQfXwAfYwAfk9gcAAA=="),
    DeckGuide("nzoth-mech-hunter", "HUNTER", "恩佐斯机械猎", "tempo",
              "BE_588 BE_553", "BE_588 BE_553 JAIL_878",
              "早期备好机械和拼装素材，争取用场攻和英雄技能收尾。",
              "AAECAR8GmacHmqcHm6cH8b8HhesHqYcIDKmfBM6bB7TAB9faB9vaB8XwB4D2B5z2B532B572B6SBCNGICAAA"),
    DeckGuide("kalec-burn-mage", "MAGE", "卡雷直伤法", "burn",
              "CATA_458 CATA_452", "CORE_DRG_107 END_022 JAIL_312",
              "先站低费随从、找法术。按法强和剩余费用计算本回合伤害，直伤可留到终结回合。",
              "AAECAf0EBLKHB7OHB4i+B+H2Bw35mwfopQeLsQfWsgfWvAeSxAesxgeqyQed2QeT2get2gf79Qe/jAgAAA=="),
    DeckGuide("amitut-holy-paladin-2", "PALADIN", "阿米图特神圣骑", "control",
              "BE_143 BE_183", "EDR_251 END_011 MEND_802",
              "用圣盾新兵过渡。生而平等和奉献可同回合处理高血量铺场，后期靠光环和阿米图特。",
              "AAECAZ8FBLSBB8ODB5f6B8OLCA2cnwTunwSF/gXP/gbI/wbLqQfErge+sgfmxQfx8Aev9gfx/AeygAgAAA=="),
    DeckGuide("sentence-quest-priest", "PRIEST", "任务牧", "value",
              "TLC_817 JAIL_940", "TLC_817 BE_220",
              "起手留寻求平衡，先挂任务，再使用神圣与暗影法术推进。",
              "AAECAa0GAqiWB9zgBw7FlAfkngfSrwebvweyxQevyQeT3wew3wfV4AfZ4Af04Afo8Qfh+gfk+gcAAA=="),
    DeckGuide("yogg-ayaya-rogue-2", "ROGUE", "尤格艾雅贼", "value",
              "JAIL_504 JAIL_503", "CATA_200 JAIL_720 TLC_515",
              "玉莲帮荷官补幸运币，黑掌的链镖可因手中的幸运币减费。",
              "AAECAaIHCMODB4aoB4eoB4ioB+WvB6XYB4jZB8OLCAuRnwT3nwTZogaQgwfBlwe0wQfFwQfVxQek2AeR2QeN2gcAAA=="),
    DeckGuide("oldy-mug-shaman", "SHAMAN", "穆格法术萨", "control",
              "JAIL_800 JAIL_805", "TLC_464 CAP_407 TIME_215",
              "通过发现补足资源，保留范围伤害挡住铺场，利用附眼战槌返场。",
              "AAECAaoIAtDbB9/lBw7RmwfQnQfwqgf8rQe8sQfDwAfTwAf3wAfH2wfK2wfN2wfa3wfg9ge3/gcAAA=="),
    DeckGuide("cthun-herald-zee-shaman", "SHAMAN", "兹伊元素萨", "tempo",
              "JAIL_800 BE_013 CATA_565", "CORE_UNG_809 CORE_WC_042 CATA_565",
              "连续打出低费元素占场，后手接元素收益和克苏恩组件。",
              "AAECAaoICMODB9C/B4LUB5vUB9DbB4jdB6f3B/OJCAvt5gbgnQexsAePvgfJwAfI5QfX6Qfm/Qe3/gfA/wf7iQgAAA=="),
    DeckGuide("vault-zoo-warlock", "WARLOCK", "铺场术", "tempo",
              "BE_085 BE_728", "TLC_603 BE_085",
              "提早启动召唤仪式，利用随从数量和增益持续施压。",
              "AAECAf0GAtvgB+35Bw7QngbXlweEmQeirQekrQelrQeorQf2wQfF8AeB9geK9geN9gfp+Qfr+QcAAA=="),
    DeckGuide("fiend-herald-control-warlock", "WARLOCK", "兆示控制术", "control",
              "CATA_190h JAIL_510", "CATA_725 CORE_ICC_055 BE_EVENT_103",
              "用低费解牌和回血拖过对手的第一波，保留清场应对铺场。",
              "AAECAf0GBOegBJvUB63ZB9vgBw2PnwSEmQeTvgfYvgfgvgfa1wfd1wew2Qex2Qe32QeN3Aea9gfp+QcAAA=="),
)

WILD_GUIDES = (
    DeckGuide("renathal-uub-reno-death-knight-280-legend-unknown-score-13-3", "DEATHKNIGHT", "王子宇宙双邪血死亡骑士", "control",
              "LOE_011 TTN_850 REV_018", "BAR_074 JAM_006 SC_000", "用低费打断和解牌稳住前期，保留雷诺的大回血。",
              "AAEBAfHhBCjDFsCPA/yjA/foA+WwBMeyBLjZBJfvBJ6qBf3EBcj4BZP7Bev/BdaABpSVBtGeBq+oBruxBv+6BsK+Boa/BqTABtvBBpbLBsLoBuTqBp/xBs7xBqT0Bq/0Bqj3BoH9BpeCB7qVB/SqB9KuB4/CB6/aB8OLCL2MCAAAAQPWgAb9xAW7sQb9xAWq6gb9xAUAAA==",
              "https://hearthstone-decks.net/renathal-uub-reno-death-knight-280-legend-unknown-score-13-3/"),
    DeckGuide("token-demon-hunter-77-legend-unknown-score-11-2", "DEMONHUNTER", "铺场布洛克斯加瞎", "tempo",
              "TIME_020 BT_427 CATA_526", "SC_000 SW_041 YOG_401", "魔种和突袭随从争场，灵魂盛宴接已发生的友方死亡补伤害。",
              "AAEBAea5AwqVzQP39gPu7QTEuAb8wAaq6gaKqgeSqgeTqgfisQcKqbwD8skDztID9fYDivcDx6wEnJoGn/EGkr8Hk+gHAAA=",
              "https://hearthstone-decks.net/token-demon-hunter-77-legend-unknown-score-11-2/"),
    DeckGuide("renathal-reno-druid-58-legend-unknown-score-16-10", "DRUID", "王子宇宙跳费德", "ramp",
              "AV_205 LOE_011 REV_018", "CS2_013 BOT_054 TSC_654", "优先跳费并留过渡解场，铺场压力大时给剧毒之种保留费用。",
              "AAEBAZICKF/kCIoO+g7DFoUXj/YC9fwC/KMDiLED6LoDr4AEiYsE5bAEx7IErsAEuNkEl+8E4qQF/cQFrekFn/MFyPgF2/oF054Gl6AGmqAGg6EGiaEGx6QGr6gG76kGpLsGrsAG88oGr4cH25cHqq8HmbEHw4sIAAABBr+VBv3EBZegBv3EBfWzBsekBvezBsekBu7eBsekBsqrB/3EBQAA",
              "https://hearthstone-decks.net/renathal-reno-druid-58-legend-unknown-score-16-10/"),
    DeckGuide("renathal-reno-hunter-10-legend-unknown-score-15-12", "HUNTER", "王子宇宙猎", "control",
              "AT_063 WC_007 LOE_011", "CORE_DS1_184 WW_331 CORE_BAR_801", "找低费互动和追踪术，保留毒蛇花与恐鳞配合。",
              "AAEBAR8o+g7JFMoUwxbAjwP8owP21gP36APm7gOU/AOpnwTlsATHsgSNtQTM5ATQ5ASX7wSwkwX9xAWt6QWX9gXI9gXI+AWFjgbLjgbUjgbQngbRngbQwAaF4gbi4wbR5Qaf8QbH9QavkgeZpweapwebpweu2AfX2gcAAAEEgAf9xAX7sAP9xAXm7gP9xAWcjgau2AcB04AErtgHAA==",
              "https://hearthstone-decks.net/renathal-reno-hunter-10-legend-unknown-score-15-12/"),
    DeckGuide("renathal-secret-mage-21-legend-unknown-score-8-5", "MAGE", "王子奥秘法", "midrange",
              "REV_515 REV_841 UNG_113", "JAM_001 BAR_074 UNG_113", "盛装歌手补奥秘，争取以低费奥秘联动豪宅管家。",
              "AAEBAf0EFPoOwI8D6OEDoIoE558E5bAEjbUE6rkEveQE/uwEl+8E/cQFh/UFyPgFh78G488G9eIGz5sHk9sHp5IICojBAvfoA/uiBLykBLztBOjoBfSbBsW6BunJBo/PBgABA9fhAv3EBfuwA/3EBbqnBv3EBQAA",
              "https://hearthstone-decks.net/renathal-secret-mage-21-legend-unknown-score-8-5/"),
    DeckGuide("lynessa-libram-paladin-38-legend-unknown-score-11-3", "PALADIN", "莱妮莎圣契骑", "midrange",
              "VAC_507 GDB_726 GDB_137", "BT_020 BOT_909 GDB_726", "先用奥尔多侍从与斩星巨刃降低圣契费用，利用阳光汲取者莱妮莎重复便宜法术。",
              "AAEBAZ8FBvfQAp3sAszrA7jFBdaABtK5BgzYxwLZ/gL9uAPruQPTvQTi0wSZjgb1lQbt3waS4Aac6Aaf6AYAAA==",
              "https://hearthstone-decks.net/lynessa-libram-paladin-38-legend-unknown-score-11-3/"),
    DeckGuide("big-quest-priest-143-legend-unknown-score-11-9", "PRIEST", "复活任务牧", "value",
              "TLC_817 KAR_114 ICC_235", "TLC_817 UNG_029 DEEP_026", "先挂寻求平衡，再用便宜法术推进；按场面决定何时召唤大随从。",
              "AAEBAa0GDIW4ArW7ArTOAo/OA4f3A8/GBc/2BZnABsWUB6iWB/TgB/OJCAnRwQLlzAKnywPi3gOitgSaoAbM1QayxQeZ/AcAAA==",
              "https://hearthstone-decks.net/big-quest-priest-143-legend-unknown-score-11-9/"),
    DeckGuide("miracle-rogue-238-legend-zeddyhs-score-19-3", "ROGUE", "巨人奇迹贼", "tempo",
              "KAR_711 REV_938 BE_721", "DED_004 DMF_515 TSC_916", "用低费过牌减巨人费用，留出法力和场位兑现一轮爆发。",
              "AAEBAaIHBvTdBO6eBqCzBsGXB6XYB4jZBwztAoK0AvW7AufdA/PdA72ABPefBLezBMGhBd/DBYzWBsP4BwAA",
              "https://hearthstone-decks.net/miracle-rogue-238-legend-zeddyhs-score-19-3/"),
    DeckGuide("renathal-reno-shudderwock-shaman-136-legend-unknown-score-24-16", "SHAMAN", "王子宇宙沙德沃克萨", "control",
              "LOE_011 GIL_820 LOOT_358", "CFM_696 WC_005 MIS_307", "用衰变和低费互动稳场，按已打出的战吼规划沙德沃克。",
              "AAEBAaoIKPoOvBTDFva9AqvnAu/3AvyjA8O2A/bWA+PuA6bvA4b6A9OABLmRBOWwBMeyBJfvBOmjBf3EBeXkBa3pBY31Bcj4BfmMBp+eBtCeBtGeBp2iBsekBqelBq+oBuupBqTABtDABtHQBq3hBsODB/SqB7f+B/P/BwAAAQbAjwP9xAXpowX9xAXTngb9xAX1swbHpAb3swbHpAbr3gbHpAYAAA==",
              "https://hearthstone-decks.net/renathal-reno-shudderwock-shaman-136-legend-unknown-score-24-16/"),
    DeckGuide("renathal-reno-warlock-1-legend-majortomhs-score-42-13", "WARLOCK", "王子宇宙术", "control",
              "LOE_011 CAP_405 CAP_404", "BE_085 ICC_041 MIS_027", "用亵渎和多米诺效应控制场面，在安全血线下用英雄技能补牌。",
              "AAEBAf0GKPoOwxbnywKAigP8owOdqQPrrAPXzgOPnwTlsATHsgSNtQS42QSX7wT9xAX5xgWt6QXI+AXT+gWm+wWAngbQngbRngadogbHpAa+pQavqAaVswaJtQaf8QbO8QaEmQf5pQf0qgeN3AfS4Afb4AeB9gfp+Qfr+QcAAAEG+7AD/cQF8bMGx6QG97MGx6QG7t4Gx6QGquoG/cQFoPYH/cQFAAA=",
              "https://hearthstone-decks.net/renathal-reno-warlock-1-legend-majortomhs-score-42-13/"),
    DeckGuide("igneous-warrior-383-legend-aloemoo-score-15-10", "WARRIOR", "火成战", "value",
              "TID_714 CS2_103 ICC_091", "ICC_281 TOY_605 TSC_940", "用定向抽牌找组件，护甲与清场争取火成熔岩吞食者的启动回合。",
              "AAEBAQcM2AKOzgL2zwKPzgOtoATlsASLlAaRqAaq6gaSpAey2AfG8QcJ+YwEjLcE784EjtQExJIFn54Gjr8G6qcH/K8HAAA=",
              "https://hearthstone-decks.net/igneous-warrior-383-legend-aloemoo-score-15-10/"),
)

PURE_PALADIN = DeckGuide("pure-paladin", "PALADIN", "Pure Paladin · 光环纯净骑", "midrange",
    "JAIL_035 JAIL_327 JAIL_397 TIME_009", "JAIL_035 JAIL_327 TLC_438 CORE_ICC_038",
    "援军光环持续拉低费随从。用警戒哨卫铺嘲讽，时间流具象等光环生效再清场。飞龙机动有前期场面或后手曲线时配套留。",
    "AAECAb7jAwicnwTuqAfvqAfwqAflwQfowQerxged3QcLyaAEupYHy6kHxK4HvrIH4sEH6sEHg8IH3NUHmd0H1+IHAAEBmt0Hnd0HAAA=", "")

CTA_PALADIN = DeckGuide("cta-paladin", "PALADIN", "cta · 战斗号角骑", "tempo",
    "LOOT_093 FP1_017 YOP_031", "LOOT_093 CORE_ICC_038 AV_137 FP1_017",
    "用低费随从干扰，战斗号角按场上空位招募。十字军光环在可攻击随从出手前铺下，决战与棱彩光束可以配套留。",
    "AAEBAb7jAwqMAc7rA4SWBcHEBcj4Ba6DBoWOBs6cBtGpBqazBgqIDvjSAoPeA5HkA8mgBOGkBJmOBvWVBoPCB5r8BwAA", "")

# Current local Decks.log references carry no attributed metagame rank.
LOCAL_GUIDES = (
    DeckGuide("broxigar", "DEMONHUNTER", "布洛克斯加传送门瞎", "midrange",
              "TIME_020 TIME_020t1 TIME_020t2", "TIME_444 CATA_528 JAIL_732 EDR_840 CORE_YOP_001",
              "留低费武器和启动牌，能安全处理恶魔时推进门户，布洛克斯加回手后找斩杀。",
              "AAECAdO+BQSongaKqgeSqgeTqgcN4fgF3v8G/oMHtpcH550HobEHwLEHkr8Hlb8HxN0Hxt0Hx90HteEHAAA=", ""),
    DeckGuide("menagerie-quest", "SHAMAN", "群山之灵任务萨", "tempo",
              "TLC_229 DINO_412 CORE_KAR_061", "TLC_229 TLC_603 CORE_UNG_205",
              "先挂群山之灵，优先用不同类型的随从推进任务。",
              "AAECAYLhBgTDgweilgeQpAf0qgcNurQE054G1J4G15cHzpsH5J0H7awHtcAH8eAH6eQHhOgHtegH5v0HAAA=", ""),
    DeckGuide("coin-rogue", "ROGUE", "梵妮莎幸运币贼", "value",
              "JAIL_407 JAIL_501 JAIL_706", "CATA_200 JAIL_720 JAIL_501",
              "用低费随从和幸运币启动资源循环。",
              "AAECAcrJBgSGqAeMrQf2yQeI2QcNkZ8E958E2aIGqP0GwZcH2a8HtMEH1cUHodgHjNkHktkHjdoHv/cHAAA=", ""),
)

# Keep one copy only alongside an opener that can use its effect.
PAIRED_KEEPS = {
    "yogg-hybrid-warrior": {"CORE_REV_990": ("FIR_929", "BE_572")},
    "kalec-burn-mage": {"TLC_364": ("JAIL_312",)},
    "vault-zoo-warlock": {"BE_094": ("TLC_603", "CORE_SCH_713", "CATA_210")},
}

LADDER_GUIDES = tuple(DeckGuide(
    f"hsguru-{entry.deck_id}", entry.hero, entry.name, entry.style, entry.signals,
    entry.openers, entry.plan, entry.code, entry.source, entry,
) for entry in ENTRIES)

# These local/archive guides pilot the same named archetype. Their deck codes,
# dedicated mulligans and card lists still belong to their original authors.
FIELD_FAMILIES = {
    "ghuun-blood-death-knight": "blood-dk", "irida-cthun-demon-hunter-2": "void-cthun-dh",
    "kalec-burn-mage": "burn-mage", "amitut-holy-paladin-2": "holy-paladin",
    "sentence-quest-priest": "quest-priest", "yogg-ayaya-rogue-2": "ayaya-rogue",
    "yogg-hybrid-warrior": "yogg-warrior", "fiend-herald-control-warlock": "harold-warlock",
    "token-demon-hunter-77-legend-unknown-score-11-2": "token-dh",
    "renathal-reno-hunter-10-legend-unknown-score-15-12": "highlander-hunter",
    "renathal-reno-shudderwock-shaman-136-legend-unknown-score-24-16": "shudder-shaman",
}


def study_for(guide, fmt):
    if not guide:
        return None
    if guide.study:
        return guide.study
    family = FIELD_FAMILIES.get(guide.key, guide.key)
    return next((entry for entry in ENTRIES if entry.format == fmt and entry.hero == guide.hero
                 and entry.family == family), None)


# Each group needs at least one of its listed cards. A different group is a
# separate part of the game plan. Study signals also include common support
# cards and are still used independently to identify observed opponents.
_HIGHLANDER = "LOE_011 ULD_003 WW_0700 WW_010 WW_815"
_ENGINES = {
    "blood-dk": ("BE_285 BE_287 BE_283",),  # Three-Blood cards
    "void-cthun-dh": ("BE_013", "JAIL_719"),
    "chef-druid": ("JAIL_860",),
    "yogg-merithra-druid": ("CATA_140", "CATA_131 END_011 TIME_702"),
    "nzoth-mech-hunter": ("BE_017", "BE_550 BE_552 BE_553 BE_588"),
    "burn-mage": ("CATA_458", "JAIL_312 TIME_855"),
    "holy-paladin": ("BE_146 BE_143",),
    "pure-paladin": ("JAIL_035 JAIL_328", "JAIL_327 JAIL_516"),
    "quest-priest": ("TLC_817",),
    "ayaya-rogue": ("JAIL_504",),
    "oldy-mug-shaman": ("JAIL_800",),
    "zee-shaman": ("JAIL_800",),
    "cthun-herald-zee-shaman": ("JAIL_800", "BE_013", "CATA_190h"),
    "vault-zoo-warlock": ("BE_085 BE_728", "TIME_026 BE_094 BE_151"),
    "harold-warlock": ("CATA_190h", "CATA_497 CATA_725 CATA_492"),
    "yogg-warrior": ("BE_009", "CAP_105 CAP_106 CAP_107"),
    "yogg-control-warrior-3": ("BE_009", "TIME_850 CATA_581 BE_557"),
    "rainbow-dk": (_HIGHLANDER, "TTN_850 JAIL_443"),
    "token-dh": ("SW_039", "BT_427 CATA_526"),
    "miracle-druid": ("JAIL_718", "TID_001 CS2_008"),
    "highlander-hunter": (_HIGHLANDER,),
    "exodia-mage": (_HIGHLANDER, "TLC_460", "AT_008"),
    "cta-paladin": ("LOOT_093",),
    "shadow-priest": ("SW_448",),
    "nzoth-rogue": ("BE_017",),
    "shudder-shaman": (_HIGHLANDER, "GIL_820"),
    "boarlock": ("SW_075",),
    "pirate-warrior": ("CAP_103 CAP_106 CAP_107", "CFM_637 DRG_056 CS3_008 CORE_NEW1_027"),
    "renathal-uub-reno-death-knight-280-legend-unknown-score-13-3": (_HIGHLANDER, "TTN_850"),
    "renathal-reno-druid-58-legend-unknown-score-16-10": (_HIGHLANDER, "AV_205 BT_130 CS2_013"),
    "renathal-secret-mage-21-legend-unknown-score-8-5": ("REV_515 REV_841 UNG_113",),
    "lynessa-libram-paladin-38-legend-unknown-score-11-3": ("VAC_507", "GDB_726 BT_020", "GDB_137 BT_025"),
    "big-quest-priest-143-legend-unknown-score-11-9": ("TLC_817", "KAR_114 ICC_235"),
    "miracle-rogue-238-legend-zeddyhs-score-19-3": ("KAR_711 BE_721",),
    "renathal-reno-warlock-1-legend-majortomhs-score-42-13": (_HIGHLANDER,),
    "igneous-warrior-383-legend-aloemoo-score-15-10": ("TID_714", "CS2_103"),
    "broxigar": ("TIME_020", "TIME_020t1", "TIME_020t2"),
    "menagerie-quest": ("TLC_229", "DINO_412 CORE_KAR_061"),
    "coin-rogue": ("JAIL_407", "JAIL_720 JAIL_504"),
}

# These particular archived lists name an additional card as their payoff.
_LIST_ENGINES = {
    "ghuun-blood-death-knight": ("BE_287",),
    "token-demon-hunter-77-legend-unknown-score-11-2": ("TIME_020",),
    "amitut-holy-paladin-2": ("BE_143",),
}

_reference_deck = lru_cache(maxsize=96)(decode_deck)


def current_card_rules(cards: Cards):
    # These cards changed in the preceding balance patch. A pre-nerf cache
    # contains all the deck IDs and would otherwise pass the overlap check.
    return (cards.get("BE_553").get("cost") == 1 and cards.get("BE_784").get("cost") == 9
            and cards.get("BE_285").get("health") == 4 and cards.get("BE_552").get("attack") == 3)


def guides_for(format_type, hero="", *, field=False):
    pool = STANDARD_GUIDES + (PURE_PALADIN,) if format_type == "FT_STANDARD" else (
        WILD_GUIDES + (CTA_PALADIN,) if format_type == "FT_WILD" else ())
    if field:
        recent = tuple(g for g in LADDER_GUIDES if g.study.format == format_type)
        codes = {g.code for g in recent}
        pool = recent + tuple(g for g in pool if g.code not in codes)
    return tuple(g for g in pool if not hero or g.hero == hero)


def validated_deck(cards: Cards, code: str, hero: str, format_type="FT_STANDARD") -> dict | None:
    """Read a constructed deck for this hero/format, retaining the real sideboard owners."""
    if hero not in CLASS_NAMES or format_type not in DECK_FORMATS or not code:
        return None
    try:
        deck = decode_deck(code)
    except (ValueError, TypeError):
        return None
    if deck["format"] != DECK_FORMATS[format_type] or len(deck["heroes"]) != 1:
        return None
    leader = cards.by_dbf.get(deck["heroes"][0], {})
    if leader.get("cardClass") != hero or leader.get("type") != "HERO":
        return None
    main = dict(deck["cards"])
    if len(main) != len(deck["cards"]) or any(dbf not in cards.by_dbf or n < 1 for dbf, n in main.items()):
        return None
    size = sum(main.values())
    ids = {cards.by_dbf[dbf]["id"] for dbf in main}
    if "JAIL_430" in ids:
        # Soulshatterer Azalina copies the other twenty cards at game start.
        if hero != "PRIEST" or size != 20 or ids.intersection(("REV_018", "JAIL_397")):
            return None
    elif size != (40 if "REV_018" in ids else 30) or size == 40 and format_type != "FT_WILD":
        return None
    selections = set()
    troops = []
    for dbf, n, owner in deck["sideboards"]:
        if dbf not in cards.by_dbf or owner not in main or n < 1 or (dbf, owner) in selections:
            return None
        selections.add((dbf, owner))
        if cards.by_dbf[owner]["id"] == "JAIL_397":
            troop = cards.by_dbf[dbf]
            if n != 1 or not troop.get("collectible") or troop.get("type") != "MINION" or troop.get("cost") != 2:
                return None
            troops.append(troop)
    if "JAIL_397" in ids and len(troops) != 1:
        return None
    return deck


def _composition(cards, deck):
    main, sides = Counter(), Counter()
    for dbf, n in deck["cards"]:
        main[cards.printing_key(cards.by_dbf[dbf]["id"])] += n
    for dbf, n, owner in deck["sideboards"]:
        sides[cards.printing_key(cards.by_dbf[owner]["id"]), cards.printing_key(cards.by_dbf[dbf]["id"])] += n
    return main, sides


def _core_evidence(cards, guide, main, printings, troop):
    family = guide.family
    groups = _ENGINES.get(family)
    if not groups:
        return (), ""  # A new family must declare its engine before it can steer play.
    available = dict(printings)
    actual = [cards.get(cid) for cid in available.values()]
    if family == "pure-paladin":
        if troop:
            available.setdefault(cards.printing_key(troop["id"]), troop["id"])
        starting_cards = actual + ([troop] if troop else [])
        if any(c.get("cardClass") == "NEUTRAL" for c in starting_cards):
            return (), "主牌或指挥官选中的随从含有中立卡，纯净收益无法在开局生效"
        if any(not (c.get("cardClass") or c.get("classes")) for c in starting_cards):
            return (), ""
    if _HIGHLANDER in groups and any(n > 1 for n in main.values()):
        return (), "实际主牌中有重复牌，宇宙条件无法在开局生效"
    if family == "chef-druid":
        expensive = next((c for c in actual if c.get("cost", 99) > 3), None)
        if expensive:
            return (), f"主厨要求全套牌不超过 3 费，主牌带有{expensive['name']}（{expensive.get('cost', '?')} 费）"
    if family == "oldy-mug-shaman" and any(c.get("type") == "MINION" and c["id"] != "JAIL_800" for c in actual):
        return (), "套牌带有其他随从，开局无法获得穆格的英雄技能"
    if family in ("zee-shaman", "cthun-herald-zee-shaman") and any(c.get("type") == "SPELL" for c in actual):
        return (), "套牌带有法术，开局无法获得兹伊的英雄技能"
    if family == "shadow-priest":
        if "JAIL_430" in main:
            return (), "阿扎莉娜从对手复制的二十张牌未知，无法确认全暗影法术条件"
        if any(c.get("type") == "SPELL" and c.get("spellSchool") != "SHADOW" for c in actual):
            return (), "套牌带有非暗影法术，黑暗主教无法在开局进入暗影形态"
    if family == "rainbow-dk" and not all(any(c.get("runeCost", {}).get(rune) for c in actual)
                                          for rune in ("blood", "frost", "unholy")):
        return (), "主牌没有集齐鲜血、冰霜和邪恶三种符文牌"
    if family.startswith("renathal-secret-mage-") and not any("SECRET" in c.get("mechanics", ()) for c in actual):
        return (), "主牌缺少能触发奥秘配套的奥秘牌"
    if "TLC_817" in groups and not {"HOLY", "SHADOW"} <= {c.get("spellSchool") for c in actual if c["type"] == "SPELL"}:
        return (), "主牌缺少推进寻求平衡所需的神圣或暗影法术"
    if family == "cta-paladin":
        recruits = sum(main[cards.printing_key(c["id"])] for c in actual
                       if c.get("type") == "MINION" and c.get("cost", 99) <= 2)
        if recruits < 3 and not troop:
            return (), "主牌中费用不超过 2 的随从不足三份，战斗号角没有完整的招募对象"
    hits = set()
    for group in groups + _LIST_ENGINES.get(guide.key, ()):
        keys = {cards.printing_key(cid) for cid in group.split()}
        found = keys.intersection(available)
        if not found:
            names = "、".join(cards.get(cid).get("name", cid) for cid in group.split())
            return (), f"缺少核心牌{names}" if len(keys) == 1 else f"核心组缺少可用牌（需要{names}中的至少一张）"
        hits.update(available[k] for k in found)
    if family == "nzoth-rogue":
        deck_copies = available.keys() & {"RLK_217", "REV_015"}
        hand_summon = {"LOOT_412", "TID_078"}
        if not deck_copies and not hand_summon <= available.keys():
            return (), "恩佐斯缺少从牌库复制的幻术师、狂欢者，或从手牌召唤的狗头人幻术师与碎冰蹒跚者组合"
        hits.update(available[k] for k in deck_copies)
        if hand_summon <= available.keys():
            hits.update(available[k] for k in hand_summon)
    if family == "boarlock":
        # Explosive Sheep kills the revived Boars and sustains the Dinomancer loop.
        # One Bat Mask alone adds at most six extra Boars to the two originals.
        discards = available.keys() & {"WON_103", "CATA_490", "TTN_463"}
        revival = {"BE_017", "UNG_830", "GVG_076"}
        can_revive = revival <= available.keys() and bool(discards)
        if not can_revive and main["DINO_402"] < 2:
            return (), "野猪要累计十次死亡，需要恩佐斯、恐龙统领、自爆绵羊及弃牌配套，或两张能铺满复制的蝙蝠面具"
        if can_revive:
            hits.update(available[k] for k in revival | discards)
        if main["DINO_402"] >= 2:
            hits.add(available["DINO_402"])
    return tuple(sorted(hits)), ""


def _core_reviews(cards, deck, hero, format_type, field, counts):
    printings = {cards.printing_key(cards.by_dbf[i]["id"]): cards.by_dbf[i]["id"] for i, _ in deck["cards"]}
    troop = next((cards.by_dbf[i] for i, _, owner in deck["sideboards"] if cards.by_dbf[owner]["id"] == "JAIL_397"), None)
    eligible = guides_for(format_type, hero, field=field) + (LOCAL_GUIDES if format_type == "FT_STANDARD" else ())
    for guide in eligible:
        if guide.hero == hero:
            core, reason = _core_evidence(cards, guide, counts, printings, troop)
            yield guide, core, reason


def verified_cores(cards: Cards, decoded: dict, hero: str, format_type: str, *, field=False):
    """List engines supported by a validated deck. These do not imply a reference-list match."""
    if not decoded or decoded["format"] != DECK_FORMATS.get(format_type) or len(decoded["heroes"]) != 1:
        return ()
    if cards.by_dbf.get(decoded["heroes"][0], {}).get("cardClass") != hero:
        return ()
    main, _ = _composition(cards, decoded)
    return tuple((guide, core) for guide, core, _ in _core_reviews(cards, decoded, hero, format_type, field, main)
                 if core)


def review_deck(cards: Cards, code: str, hero: str, data_version: int | None, format_type="FT_STANDARD",
                *, field=False) -> tuple[DeckMatch | None, str]:
    """Return the supported reference, or the reason a unique close reference lost its engine."""
    if data_version != DATA_VERSION or not current_card_rules(cards):
        return None, ""
    deck = validated_deck(cards, code, hero, format_type)
    if deck is None:
        return None, ""
    counts, side_counts = _composition(cards, deck)
    size = sum(counts.values())
    matches, rejected = [], []
    for guide, core, reason in _core_reviews(cards, deck, hero, format_type, field, counts):
        try:
            reference, ref_sides = _composition(cards, _reference_deck(guide.code))
        except KeyError:
            continue  # Incomplete local card cache cannot verify this reference.
        overlap = sum((counts & reference).values())
        if size != sum(reference.values()) or overlap * 4 < size * 3:
            continue
        if not core:
            rejected.append((overlap, guide.family, reason))
            continue
        match = DeckMatch(guide, size, overlap, core, tuple(sorted((reference - counts).items())),
                          tuple(sorted((counts - reference).items())), counts == reference, side_counts == ref_sides)
        matches.append(((overlap, match.exact, guide.code == code), match))
    if not matches:
        if not rejected:
            return None, ""
        highest = max(overlap for overlap, _, _ in rejected)
        explanations = {(family, reason) for overlap, family, reason in rejected if overlap == highest}
        if len(explanations) != 1:
            return None, ""
        _, reason = explanations.pop()
        return None, f"主牌重合 {highest}/{size} 张，{reason}。" if reason else ""
    best = max(score for score, _ in matches)
    winners = [match for score, match in matches if score == best]
    if len({(m.guide.family, m.guide.style) for m in winners}) != 1:
        return None, ""
    # Tied references of the same plan still justify playing that plan. Prefer
    # the real sideboard, then the pool order (current study first in field mode).
    return next((m for m in winners if m.sideboard_exact), winners[0]), ""


def match_deck(cards: Cards, code: str, hero: str, data_version: int | None,
               format_type="FT_STANDARD", *, field=False) -> DeckMatch | None:
    """Match actual engines and starting conditions, then rank same-size references."""
    return review_deck(cards, code, hero, data_version, format_type, field=field)[0]


def unmet_core(cards: Cards, code: str, hero: str, data_version: int | None, format_type="FT_STANDARD", *, field=False):
    """Explain a unique near-reference rejection when a real engine or starting condition is missing."""
    return review_deck(cards, code, hero, data_version, format_type, field=field)[1]


def identify_deck(cards: Cards, code: str, hero: str, data_version: int | None,
                  format_type="FT_STANDARD", *, field=False) -> DeckGuide | None:
    match = match_deck(cards, code, hero, data_version, format_type, field=field)
    return match.guide if match else None


# Pairs of distinct cards that distinguish early plans within a class.
# Only count cards the opponent publicly played, never cards in their hand.
MATCHUP_SIGNALS = {
    "pure-paladin": {"JAIL_035", "JAIL_327", "JAIL_397"},
    "yogg-hybrid-warrior": {"CAP_105", "CAP_107", "CAP_106"},
    "yogg-control-warrior-3": {"CORE_EX1_606", "TIME_750", "CATA_581", "TIME_850"},
    "kalec-burn-mage": {"CATA_485", "TIME_855", "CATA_458"},
    "nzoth-mech-hunter": {"BE_553", "BE_552", "BE_588"},
    "oldy-mug-shaman": {"JAIL_801", "JAIL_805", "TIME_215"},
    "cthun-herald-zee-shaman": {"CORE_WC_042", "CATA_565", "BE_870"},
    "vault-zoo-warlock": {"BE_085", "CATA_210", "BE_728"},
    "fiend-herald-control-warlock": {"JAIL_510", "JAIL_511", "CATA_725"},
}


def observed_opponent(hero, public_plays, format_type="FT_STANDARD", *, field=False):
    matches = []
    for guide in guides_for(format_type, hero, field=field):
        signals = (set(guide.signatures.split()) if guide.study or format_type == "FT_WILD"
                   else MATCHUP_SIGNALS.get(guide.key, set()))
        hits = signals & public_plays
        if len(hits) >= 2 and (format_type != "FT_WILD" or hits - {"REV_018", "LOE_011", "WW_0700", "ETC_080"}):
            matches.append(guide)
    if field and matches:
        families = {(study.family if (study := study_for(g, format_type)) else g.key) for g in matches}
        if len(families) == 1:
            return matches[0]
    return matches[0] if len(matches) == 1 else None


@dataclass(frozen=True)
class ArenaPlan:
    early: int = 7
    removal: int = 5
    refill: int = 4
    expensive: int = 4
    style: str = "midrange"


# Soft targets per 30 cards. A class with repeatable damage can devote more
# slots to early bodies. The confirmed draft can override this starting point.
ARENA_PLANS = {
    "HUNTER": ArenaPlan(9, 4, 4, 3), "DEMONHUNTER": ArenaPlan(8, 4, 4, 3),
    "PALADIN": ArenaPlan(8, 5, 4, 4), "ROGUE": ArenaPlan(8, 4, 5, 3),
    "SHAMAN": ArenaPlan(8, 5, 4, 4), "DEATHKNIGHT": ArenaPlan(7, 5, 4, 4),
    "WARLOCK": ArenaPlan(8, 6, 3, 4), "DRUID": ArenaPlan(7, 6, 4, 5),
    "WARRIOR": ArenaPlan(7, 6, 4, 5), "PRIEST": ArenaPlan(7, 6, 5, 5),
    "MAGE": ArenaPlan(7, 5, 5, 4),
}


def curve_style(profile, default="midrange"):
    """Infer a style from observed curve/removal counts when enough cards are known."""
    known = profile.get("known", 0)
    if known >= 12:
        heavy = profile["expensive"] >= known * .20 and profile["removal"] >= known * .16
        clears = (profile["expensive"] >= known * .13 and profile.get("aoe", 0) >= 2
                  and profile["removal"] >= known * .25)
        if heavy or clears:
            return "control"
        if profile["early_board"] >= known * .30 and profile["expensive"] <= known * .18:
            return "tempo"
    return default


def arena_plan(hero, profile):
    base = ARENA_PLANS.get(hero, ArenaPlan())
    style = curve_style(profile, default=None)
    if style == "control":
        return ArenaPlan(base.early, max(6, base.removal), base.refill, 4, style)
    if style == "tempo":
        return ArenaPlan(max(8, base.early), base.removal, base.refill, 3, style)
    return base
