"""Card identities and printed rules from HearthstoneJSON, with live-tag precedence."""
from __future__ import annotations

import base64
import json
import re
import urllib.request
from pathlib import Path

from .config import DATA, RESOURCE_ROOT

CARD_URL = "https://api.hearthstonejson.com/v1/latest/zhCN/cards.json"


def plain_text(value: str) -> str:
    return re.sub(r"<[^>]*>|\[x\]|\$a?|&|#", "", value).replace("\n", "").split("~GAMEPLAY")[0]


def printed_text(card: dict) -> str:
    """Readable base text for the collection view, without in-game counters."""
    raw = card.get("text", "").split("@")[0]
    # The zhCN data appends the dbfId and two split halves to Fission cards.
    if "裂变" in raw:
        raw = re.split(r"(?<=[。！])\d{5,}", raw, maxsplit=1)[0]
    raw = re.split(r"(?<=[。！])0<i>（", raw, maxsplit=1)[0]
    text = plain_text(raw)
    if card.get("id") in {"BE_013t1", "BE_013t2", "BE_013t3", "BE_013t4"}:
        text = text.replace("。0", "。\n四倍效果　", 1)
    return re.sub(r"\{\d+\}", "X", text)


def decode_deck(code: str) -> dict:
    data = iter(base64.b64decode(code, validate=True))

    def varint():
        number = shift = 0
        for _ in range(10):
            byte = next(data)
            number |= (byte & 127) << shift
            if byte < 128:
                return number
            shift += 7
        raise ValueError("Invalid deckstring varint")

    try:
        reserved, version, fmt = varint(), varint(), varint()
        if reserved != 0 or version != 1:
            raise ValueError("Unsupported deckstring version")
        heroes = [varint() for _ in range(varint())]
        entries = []
        for count in (1, 2):
            for _ in range(varint()):
                entries.append((varint(), count))
        for _ in range(varint()):
            entries.append((varint(), varint()))
        sideboards = []
        if next(data, 0) == 1:
            for count in (1, 2):
                for _ in range(varint()):
                    sideboards.append((varint(), count, varint()))
            for _ in range(varint()):
                sideboards.append((varint(), varint(), varint()))
        return {"format": fmt, "heroes": heroes, "cards": entries, "sideboards": sideboards}
    except StopIteration as exc:
        raise ValueError("Truncated deckstring") from exc


class Cards:
    def __init__(self, path: str | Path | None = None, data: list[dict] | None = None, auto_download: bool = True):
        self.path = Path(path) if path else DATA / "cards.json"
        if data is None:
            source = self.path
            if path is None and not source.exists() and RESOURCE_ROOT / "runtime" != DATA:
                source = RESOURCE_ROOT / "runtime/cards.json"
            if source.exists():
                data = json.loads(source.read_text(encoding="utf-8"))
            elif auto_download:
                try:
                    downloaded = self.download(self.path)
                    data = list(downloaded.by_id.values())
                except Exception as exc:
                    raise RuntimeError("本地卡牌资料不存在，首次运行需联网下载 HearthstoneJSON。请检查网络后重试。") from exc
            else:
                data = []
        self.by_id = {c["id"]: c for c in data}
        self.by_dbf = {c["dbfId"]: c for c in data if "dbfId" in c}
        self._printing_keys: dict[str, str] = {}

    def get(self, card_id: str) -> dict:
        return self.by_id.get(card_id, {})

    def printing_key(self, card_id: str) -> str:
        """Unify an official Core/Legacy reprint only when its printed rules agree."""
        card = self.get(card_id)
        if not card.get("countAsCopyOfDbfId") and not card_id.startswith(("CORE_", "LEG_")):
            return card_id
        if card_id not in self._printing_keys:
            base = self.by_dbf.get(card.get("countAsCopyOfDbfId"), {})
            if not base and card_id.startswith(("CORE_", "LEG_")):
                base = self.get(card_id.split("_", 1)[1])
            fields = ("name", "type", "cardClass", "classes", "cost", "attack", "health", "durability",
                      "rarity", "races", "race", "spellSchool", "mechanics", "overload", "spellDamage",
                      "runeCost", "referencedTags")
            same = (card.get("collectible") and base.get("collectible")
                    and all(card.get(field) == base.get(field) for field in fields)
                    and card.get("text", "") == base.get("text", ""))
            self._printing_keys[card_id] = base["id"] if same else card_id
        return self._printing_keys[card_id]

    def same_printing(self, first: str, second: str) -> bool:
        return bool(first and second and self.printing_key(first) == self.printing_key(second))

    def __len__(self):
        return len(self.by_id)

    def deck(self, code: str) -> list[dict]:
        return [{**self.by_dbf.get(dbf, {"dbfId": dbf, "name": "未知卡牌"}), "count": count}
                for dbf, count in decode_deck(code)["cards"]]

    def enrich(self, state):
        for entity in state.entities.values():
            card = self.get(entity.card_id)
            if not card:
                continue
            if not entity.name or entity.name.startswith("UNKNOWN"):
                entity.name = card.get("name", entity.card_id)
            # Never override changed costs, damage, enchantments, zeroed stats or silence.
            for key, tag in (("type", "CARDTYPE"), ("cost", "COST"), ("attack", "ATK"), ("health", "HEALTH")):
                if key in card:
                    entity.tags.setdefault(tag, str(card[key]))
        return state

    @classmethod
    def download(cls, path: str | Path | None = None):
        target = Path(path) if path else DATA / "cards.json"
        request = urllib.request.Request(CARD_URL, headers={"User-Agent": "LushiLocal/0.1"})
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read(40_000_000)
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) < 1000 or not all("id" in c for c in data):
            raise ValueError("卡牌数据库格式不正确")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".download")
        temp.write_bytes(raw)
        temp.replace(target)
        return cls(target, data=data)
