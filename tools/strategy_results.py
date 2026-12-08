"""Group recorded, full matches by strategy revision, game patch, mode and deck."""
import argparse
from collections import Counter, defaultdict
import json
from math import sqrt
from pathlib import Path


def summarize(rows, revision=None):
    groups = defaultdict(Counter)
    excluded = Counter()
    for row in rows:
        version = row.get("policy_revision") or "历史未标记"
        if revision and revision != version:
            continue
        if row.get("joined_in_progress") is not False:
            excluded["中途接管或起点未知"] += 1
            continue
        outcome = row.get("result")
        if outcome not in ("WON", "LOST", "CONCEDED"):
            excluded["平局或结果未知"] += 1
            continue
        key = (version, row.get("data_version"), row.get("mode"), row.get("format"), row.get("hero_class") or "未知职业",
               row.get("strategy_profile") or row.get("deck") or "未知套牌")
        groups[key][outcome] += 1
    results = []
    for (version, patch, mode, fmt, hero, deck), counts in groups.items():
        games = sum(counts.values())
        rate = counts["WON"] / games
        z = 1.96
        scale = 1 + z**2 / games
        centre = (rate + z**2 / (2 * games)) / scale
        radius = z * sqrt(rate * (1 - rate) / games + z**2 / (4 * games**2)) / scale
        results.append(dict(revision=version, data_version=patch, mode=mode, format=fmt, hero=hero, deck=deck,
                            games=games, wins=counts["WON"], losses=games-counts["WON"], win_rate=round(rate, 4),
                            wilson_95=[round(max(0, centre-radius), 4), round(min(1, centre+radius), 4)]))
    return {"groups": results, "excluded": dict(excluded)}


def main():
    parser = argparse.ArgumentParser(description="按补丁、模式、职业和策略汇总完整实战结果")
    parser.add_argument("history", type=Path, nargs="?",
                        default=Path(__file__).resolve().parents[1] / "runtime/history.jsonl")
    parser.add_argument("--revision", help="只看指定策略修订")
    args = parser.parse_args()
    with args.history.open(encoding="utf-8-sig") as stream:
        result = summarize((json.loads(line) for line in stream if line.strip()), args.revision)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
