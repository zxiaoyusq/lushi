from __future__ import annotations
import argparse
import json
import sys
import threading


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="炉石本地控制器")
    parser.add_argument("command", choices=["run", "observe", "diagnose", "check", "enable-logs"])
    parser.add_argument("--mode", choices=["casual", "standard", "wild", "arena"], default="casual")
    parser.add_argument("--arena-entries", type=int, default=1, help="竞技场最多使用几张现有通票；0 仅续已有轮次")
    parser.add_argument("--deck", default="快攻瞎")
    parser.add_argument("--games", type=int, default=1)
    args = parser.parse_args()
    from .config import Config, DATA, decks
    config = Config.load()
    config.mode, config.deck_name, config.max_games = args.mode, args.deck, args.games
    config.arena_entries = args.arena_entries
    config.schedule_enabled = False
    if args.command == "enable-logs":
        from .backend import enable_backend_logs

        try:
            message = enable_backend_logs(config)
        except OSError as error:
            parser.exit(1, f"无法写入炉石日志配置：{error}\n")
        print(message)
    elif args.command == "check":
        config.validate()
        from .backend import deck_install
        from .logs import LogFollower
        install = deck_install(config, sync=True)
        f = LogFollower(install)
        f.poll()
        result = {"install": install, "decks": [{k: v for k, v in d.items() if k != "code"} for d in decks(install)],
                  "power_log": str(f.path), "game_type": f.parser.state.game_type}
        if config.backend == "macos":
            from .config import log_config_path, mac_log_setup_issue
            from .logs import client_data_version
            from .mac_driver import mac_permissions
            try:
                result["mac_permissions"] = mac_permissions()
            except RuntimeError as error:
                result["mac_permissions_error"] = str(error)
            session = f.path.parent if f.path else None
            result.update(log_config=str(log_config_path()), log_setup_issue=mac_log_setup_issue(install, config.mode),
                          client_data_version=client_data_version(session),
                          game_logs={name: bool(session and (session / name).is_file())
                                     for name in ("Power.log", "Decks.log", "Arena.log")})
        print(json.dumps(result, ensure_ascii=False))
    elif args.command == "diagnose":
        from .vision import Vision
        if config.backend == "macos":
            from .mac_driver import MacDriver
            driver = MacDriver(threading.Event(), config.install_dir, read_only=True)
        elif config.backend == "mumu":
            from .backend import open_mumu
            from .mumu import MuMuDriver
            driver = MuMuDriver(threading.Event(), open_mumu(config), read_only=True)
        else:
            from .driver import WindowsDriver
            driver = WindowsDriver(threading.Event(), config.install_dir, read_only=True)
        try:
            frame = driver.capture()
            rect = driver.rect()
        finally:
            if hasattr(driver, "close"):
                driver.close()
        scene = Vision().read(frame)
        DATA.mkdir(parents=True, exist_ok=True)
        frame.save(DATA/"diagnostic.png")
        result = {"kind": scene.kind, "boxes": [b.__dict__ for b in scene.boxes], "rect": rect}
        (DATA/"diagnostic.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
    else:
        from .engine import Engine
        def emit(event):
            if event["event"] != "snapshot":
                print(json.dumps(event, ensure_ascii=False, default=str), flush=True)
        engine = Engine(config, emit=emit)
        try: engine.run(observe=args.command == "observe")
        except KeyboardInterrupt: engine.stop()


if __name__ == "__main__": main()
