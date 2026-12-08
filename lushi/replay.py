"""Read-only Power.log replay. Never loads the Windows input driver."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime
import json
from pathlib import Path
from .logs import client_data_version, queued_deck_code
from .state import PowerParser
from .strategy_library import ladder_applies, ladder_cards_apply, snapshot_applies


def replay(path: Path, policy=None, *, deck_code="", arena_deck=(), arena_class="", deck_game=1, played_on=None) -> dict:
    parser = PowerParser()
    games = []
    action_counts = Counter()
    option_packets = 0
    legal_actions = 0
    local_turn_options = 0
    decisions = 0
    in_options = False
    data_version = client_data_version(path.parent)
    if played_on is None:
        try:
            played_on = datetime.strptime(path.parent.name, "Hearthstone_%Y_%m_%d_%H_%M_%S").date()
        except ValueError:
            pass
    field = ladder_applies(data_version, played_on)
    mechanics = ladder_cards_apply(data_version, played_on)
    guide_version = data_version if mechanics or snapshot_applies(data_version, played_on) else None
    profile_key = None

    def observe_options():
        nonlocal option_packets, legal_actions, local_turn_options, decisions, profile_key
        state = parser.state
        option_packets += 1
        legal_actions += sum(option.legal for option in state.options)
        local_turn_options += int(state.my_turn)
        if policy:
            key = (state.game_number, state.game_type, state.format_type, policy.hero_class(state, state.local_id))
            if key != profile_key:
                if len(games) + 1 == deck_game:
                    policy.bind_deck(state, guide_version, deck_code or queued_deck_code(path.parent, state),
                                     arena_deck, arena_class, field=field, mechanics=mechanics)
                else:
                    policy.bind_deck(state, guide_version, queued_deck_code(path.parent, state),
                                     field=field, mechanics=mechanics)
                profile_key = key
            action = policy.choose(state)
            if action:
                decisions += 1
                action_counts[action.kind] += 1

    def game_summary():
        state = parser.state
        return {
            "mode": state.game_type,
            "format": state.format_type,
            "local_player": state.local_id,
            "turn": state.turn,
            "complete": state.complete,
            "result": state.result,
            "entities": len(state.entities),
            "data_version": data_version,
            "strategy_profile": policy.profile_name if policy and profile_key and profile_key[0] == state.game_number else None,
        }

    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            options_line = "GameState.DebugPrintOptions()" in line
            new_packet = "GameState.DebugPrintOptions() - id=" in line
            if in_options and (not options_line or new_packet):
                observe_options()
            in_options = options_line
            if "GameState.DebugPrintPower() - CREATE_GAME" in line and parser.state.created:
                games.append(game_summary())
            parser.feed(line.rstrip("\r\n"))
        if in_options:
            observe_options()
    if parser.state.created:
        games.append(game_summary())
    return {
        "games": games,
        "option_packets": option_packets,
        "legal_actions_seen": legal_actions,
        "option_packets_on_local_turn": local_turn_options,
        "decisions": decisions,
        "actions": dict(action_counts),
    }


def main():
    command = argparse.ArgumentParser(description="只读回放 Power.log，不执行游戏操作")
    command.add_argument("path", type=Path)
    command.add_argument("--policy", action="store_true", help="同时评估当前策略（不控制鼠标）")
    command.add_argument("--deck-code", default="", help="该场标准或狂野对局使用的实际卡组代码")
    command.add_argument("--arena-deck", type=Path, help="该轮含 hero_class 和 deck 的竞技场选牌快照 JSON")
    command.add_argument("--deck-game", type=int, default=1, help="该卡表对应日志中的第几局，默认第 1 局")
    command.add_argument("--played-on", type=date.fromisoformat, help="另存的日志可指定实际对战日期 YYYY-MM-DD")
    args = command.parse_args()
    policy = None
    if args.policy:
        from .cards import Cards
        from .policy import Policy
        policy = Policy(Cards())
    arena = json.loads(args.arena_deck.read_text(encoding="utf-8-sig")) if args.arena_deck else {}
    print(json.dumps(replay(args.path, policy, deck_code=args.deck_code,
                            arena_deck=arena.get("deck", ()), arena_class=arena.get("hero_class", ""),
                            deck_game=args.deck_game, played_on=args.played_on),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
