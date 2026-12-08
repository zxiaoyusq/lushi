"""Launch the local desktop controller without importing the engine on startup."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import traceback


def _bundle_check(output: Path | None = None) -> bool:
    """Exercise native dependencies and OCR without opening Tk or touching the game."""
    import json
    from datetime import datetime, timezone
    from importlib import import_module
    import tempfile
    from lushi.config import ROOT
    report = {"ok": False, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "frozen": bool(getattr(sys, "frozen", False)), "checks": {}}
    output = output or ROOT / "bundle-check.json"
    try:
        import cv2
        import numpy as np
        import onnxruntime as ort
        import tkinter
        from PIL import Image, ImageDraw, ImageFont
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.exceptions import InvalidSignature
        from lushi.cards import Cards
        from lushi.engine import Engine
        from lushi.licensing import LicenseError, LicenseManager
        from lushi.vision import Vision
        interpreter = tkinter.Tcl()
        report["checks"]["tk_runtime"] = {"tcl": interpreter.eval("info patchlevel"), "tk": tkinter.TkVersion}
        if sys.platform == "darwin":
            from AppKit import NSRunningApplication
            from Quartz import CGWindowListCopyWindowInfo
            from lushi.mac_driver import MacDriver
            if not NSRunningApplication or not callable(CGWindowListCopyWindowInfo):
                raise RuntimeError("macOS native window APIs unavailable")
            driver_classes = (MacDriver,)
        else:
            from lushi.mumu import MuMuDevice
            from lushi.mumu_logs import MuMuLogs
            driver_classes = (MuMuDevice, MuMuLogs)
        report["checks"]["runtime_modules"] = [module.__module__ for module in (Engine, *driver_classes)]
        # RFC 8032 test vector 1: public key and signature only; no private key is bundled.
        public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        signature = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555f"
                                  "b8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        key = Ed25519PublicKey.from_public_bytes(public)
        key.verify(signature, b"")
        try:
            key.verify(signature, b"changed")
        except InvalidSignature:
            pass
        else:
            raise RuntimeError("Ed25519 failed to reject modified data")
        report["checks"]["ed25519"] = "valid signature accepted; modified message rejected"
        with tempfile.TemporaryDirectory(prefix="lushi-bundle-check-") as temporary:
            manager = LicenseManager(cache_path=Path(temporary) / "absent-license.json")
            config = manager._config()
            report["checks"]["issuer_pin"] = config["pin"]
            if len(manager.device_id) != 64:
                raise RuntimeError("Device ID lookup failed")
            report["checks"]["device_id"] = "available"
            try:
                manager.require_valid()
            except LicenseError as exc:
                if exc.code != "NOT_ACTIVATED":
                    raise
            else:
                raise RuntimeError("Missing authorization was not rejected")
            invalid_file = Path(temporary) / "invalid.lushi-license"
            invalid_file.write_text("{}", encoding="utf-8")
            try:
                manager.import_offline(invalid_file)
            except LicenseError as exc:
                if exc.code != "INVALID_LEASE":
                    raise
            else:
                raise RuntimeError("Invalid authorization file was not rejected")
            if manager.cache_path.exists():
                raise RuntimeError("Invalid authorization file was cached")
        report["checks"]["license_gate"] = "unactivated client and invalid authorization file denied"
        report["checks"]["opencv"] = {"version": cv2.__version__,
                                         "sample_shape": list(cv2.cvtColor(np.zeros((8, 8, 3), dtype=np.uint8), cv2.COLOR_BGR2GRAY).shape)}
        report["checks"]["onnxruntime"] = {"version": ort.__version__, "providers": ort.get_available_providers()}
        if "CPUExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("ONNX CPU provider missing")
        sample = Image.new("RGB", (640, 160), "white")
        ImageDraw.Draw(sample).text((30, 45), "LUSHI 123", fill="black", font=ImageFont.load_default(size=48))
        scene = Vision().read(sample)
        if not scene.boxes or not any("123" in box.text for box in scene.boxes):
            raise RuntimeError("Packaged OCR models failed a real text-recognition check")
        report["checks"]["ocr"] = {"recognized": [box.text for box in scene.boxes], "model_inference": True}
        cards = Cards(auto_download=False)
        if len(cards) < 1000:
            raise RuntimeError("Public card database missing from bundle")
        report["checks"]["cards"] = len(cards)
        if report["frozen"]:
            native_modules = []
            suffix = "*.so" if sys.platform == "darwin" else "*.pyd"
            for path in sorted((Path(sys._MEIPASS) / "lushi").glob(suffix)):
                name = "lushi." + path.name.split(".")[0]
                module_path = Path(import_module(name).__file__)
                if module_path.resolve() != path.resolve():
                    raise RuntimeError(f"Packaged module fell back to Python: {name}")
                native_modules.append(name)
            report["checks"]["native_modules"] = native_modules
        from lushi.strategy_library import ARENA_PLANS, DATA_VERSION, LOCAL_GUIDES, PATCH, guides_for, match_deck
        totals = {}
        for fmt in ("FT_STANDARD", "FT_WILD"):
            guides = guides_for(fmt, field=True)
            for guide in guides + (LOCAL_GUIDES if fmt == "FT_STANDARD" else ()):
                match = match_deck(cards, guide.code, guide.hero, DATA_VERSION, fmt, field=True)
                if not match or match.guide != guide or not match.exact or not match.core_cards:
                    raise RuntimeError(f"Bundled deck does not match its guide: {guide.key}")
            totals[fmt] = len(guides)
        from lushi.ladder_snapshot import ENTRIES, META_CHECKED_UTC
        report["checks"]["strategy_library"] = {"patch": PATCH, **totals, "arena_classes": len(ARENA_PLANS),
                                                "local_guides": len(LOCAL_GUIDES), "core_cards_verified": True,
                                                "hsguru_archetypes": len(ENTRIES), "hsguru_snapshot": META_CHECKED_UTC}
        report["ok"] = True
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["traceback"] = traceback.format_exc()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout:
        print("Bundle check passed" if report["ok"] else "Bundle check failed", flush=True)
    return report["ok"]


def _enable_per_monitor_dpi():
    """Set the coordinate space before Tk creates any windows on Windows."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        setter = user32.SetProcessDpiAwarenessContext
    except AttributeError:
        # Older Windows 10 builds expose per-monitor v1 through shcore instead.
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        result = shcore.SetProcessDpiAwareness(2)
        if result not in (0, -2147024891):  # S_OK or awareness already supplied by a manifest.
            raise OSError(f"设置高 DPI 模式失败：0x{result & 0xffffffff:08x}")
        return
    setter.argtypes = [ctypes.c_void_p]
    setter.restype = wintypes.BOOL
    if setter(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        return
    error = ctypes.get_last_error()
    if error != 5:
        raise ctypes.WinError(error)
    # A manifest or runtime may already have fixed the process default. Explicitly
    # set this UI thread before creating its windows instead of ignoring failure.
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    if not user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4)):
        raise ctypes.WinError(ctypes.get_last_error())


def main():
    parser = argparse.ArgumentParser(description="炉石本地托管控制台")
    parser.add_argument("--smoke-test", action="store_true", help="创建并关闭控制台，不启动游戏操作")
    parser.add_argument("--bundle-check", action="store_true", help="无界面检查 OCR、原生依赖与授权验签")
    parser.add_argument("--check-output", type=Path, help="保存 bundle-check JSON 的位置")
    args = parser.parse_args()
    if args.bundle_check:
        raise SystemExit(0 if _bundle_check(args.check_output) else 1)
    _enable_per_monitor_dpi()
    from lushi.ui import App
    app = App(smoke=args.smoke_test)
    if args.smoke_test:
        app.update_idletasks()
        app.update()
        app._snapshot({"phase": "observing", "games": 1, "wins": 1, "losses": 0,
                       "actions": 12, "turn": 4, "hand": [{"name": "测试手牌"}],
                       "board": "仅测试控制台布局与事件，不执行游戏操作。", "elapsed": 90})
        app.update()
        print(f"UI smoke passed: {app.winfo_width()}x{app.winfo_height()}, {len(app.tabs.tabs())} tabs")
        app.destroy()
        return
    app.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        error = traceback.format_exc()
        if sys.platform == "darwin":
            directory = Path.home() / "Library/Application Support/LushiLocal/runtime"
        else:
            directory = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                         else Path(__file__).resolve().parent) / "runtime"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "startup-error.log").write_text(error, encoding="utf-8")
        if sys.stderr:
            print(error, file=sys.stderr)
        if "--bundle-check" not in sys.argv:
            try:
                from tkinter import Tk, messagebox
                root = Tk()
                root.withdraw()
                messagebox.showerror("启动失败", f"控制台未能启动，详情已保存到：\n{directory / 'startup-error.log'}\n\n{error.splitlines()[-1]}", parent=root)
                root.destroy()
            except Exception:
                pass
        raise SystemExit(1)

