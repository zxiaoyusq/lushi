"""Exercise device selection through the Tk controller without sending game input."""
import threading
import tkinter as tk
from dataclasses import replace
from types import SimpleNamespace

import pytest

from lushi import backend, ui
from lushi.config import Config


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    windows = tmp_path_factory.mktemp("windows-game")
    (windows / "Hearthstone.exe").touch()
    config = Config(backend="windows", install_dir=str(windows))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ui, "BACKEND_LABELS", {"Windows 客户端": "windows", "MuMu 模拟器": "mumu"})
        patch.setattr(Config, "load", classmethod(lambda cls: replace(config)))
        patch.setattr(ui.LicenseManager, "status", lambda _: {"valid": True})
        patch.setattr(ui, "decks", lambda name: [{"name": str(name), "format": 2}])
        patch.setattr(backend, "deck_install", lambda c, *, sync=False:
                      f"模拟器牌组 {c.mumu_index}" if c.backend == "mumu" else c.install_dir)
        try:
            app = ui.App(smoke=True)
        except tk.TclError as exc:
            if "display" in str(exc).lower():
                pytest.skip(str(exc))
            raise
        app.withdraw()
        yield app, config
        app.destroy()


@pytest.fixture
def console(controller):
    app, config = controller
    app.config_data = replace(config)
    app.backend_var.set("Windows 客户端")
    app.instance_var.set("0")
    app._instance_chosen = False
    app.running = app.observe = False
    app._device_changed()
    assert not app._device_jobs
    return app


def finish_next(app, kind):
    event = app.events.get(timeout=3)
    assert event["event"] == "_device_done" and event["request"][0] == kind
    app._finish_device_work(event)


def test_discover_select_only_running_instance_and_read_its_decks(console, monkeypatch):
    app = console
    device_threads = []

    def detect(config):
        device_threads.append(threading.get_ident())
        assert config.backend == "mumu"
        return [SimpleNamespace(index=3, name="安卓设备")]

    monkeypatch.setattr(backend, "list_mumu_instances", detect)
    app.backend_var.set("MuMu 模拟器")
    app._device_changed()
    finish_next(app, "instances")
    finish_next(app, "decks")
    assert len(device_threads) == 1 and device_threads[0] != threading.get_ident()
    assert app.instance_var.get() == "3 · 安卓设备"
    assert "3 · 安卓设备" in app.device_status_var.get()
    assert "MuMu #3" in app.badge_var.get()
    assert app.deck_combo.cget("values") == ("模拟器牌组 3",)
    assert "安卓应用" in app.focus_help_var.get()
    selected = app._read_config()
    assert (selected.backend, selected.mumu_index) == ("mumu", 3)


def test_stopped_saved_instance_is_never_replaced_by_another_running_instance(console, monkeypatch):
    app = console
    app._instance_chosen = True
    app.instance_var.set("4")
    monkeypatch.setattr(backend, "list_mumu_instances", lambda _: [SimpleNamespace(index=2, name="另一个")])
    app.backend_var.set("MuMu 模拟器")
    app._device_changed()
    finish_next(app, "instances")
    assert app._device_config().mumu_index == 4
    assert "未运行" in app.device_status_var.get() and not app._device_jobs
    assert app.instance_combo.cget("values") == ("2 · 另一个",)


def test_late_deck_read_cannot_replace_new_instance_or_its_table(console, monkeypatch):
    app = console
    started, release = threading.Event(), threading.Event()

    def log_source(config, *, sync):
        assert config.backend == "mumu" and sync
        if config.mumu_index == 0:
            started.set()
            assert release.wait(3)
        return f"牌组 {config.mumu_index}"

    monkeypatch.setattr(backend, "deck_install", log_source)
    app.backend_var.set("MuMu 模拟器")
    app._device_changed(detect=False)
    try:
        assert started.wait(3)
        app.last_snapshot["hand"] = ["旧设备手牌"]
        app.instance_var.set("2 · 第二台")
        app._select_instance()
        finish_next(app, "decks")
    finally:
        release.set()
    finish_next(app, "decks")
    assert app.deck_combo.cget("values") == ("牌组 2",)
    assert "MuMu #2" in app.deck_info_var.get() and not app.last_snapshot


def test_offline_strategy_library_uses_only_selected_instance_cache(console, monkeypatch):
    app = console
    app.backend_var.set("MuMu 模拟器")
    app.instance_var.set("7 · 安卓设备")
    reads, shown = [], []

    def log_source(config, *, sync=False):
        reads.append((config.backend, config.mumu_index, sync))
        if sync:
            raise RuntimeError("设备离线")
        return "mirror7"

    monkeypatch.setattr(backend, "deck_install", log_source)
    monkeypatch.setattr(app, "_show_strategy_library", lambda root, cached: shown.append((root, cached)))
    app._open_strategy_library()
    finish_next(app, "strategy-library")
    assert reads == [("mumu", 7, True), ("mumu", 7, False)]
    assert shown == [("mirror7", True)]


def test_log_setup_stays_bound_to_selected_device_and_recovers_controls(console, monkeypatch):
    app = console
    started, release = threading.Event(), threading.Event()
    used = []

    def setup(config):
        used.append((config.backend, config.mumu_index))
        started.set()
        assert release.wait(3)
        return "配置完成"

    monkeypatch.setattr(backend, "enable_backend_logs", setup)
    monkeypatch.setattr(ui.messagebox, "showinfo", lambda *a, **kw: pytest.fail("过时的设备弹窗"))
    app.backend_var.set("MuMu 模拟器")
    app.instance_var.set("3 · 安卓设备")
    app._enable_logs()
    try:
        assert started.wait(3)
        assert app.log_setup_busy and app.observe_button.instate(["disabled"])
        app._enable_logs()
        app.backend_var.set("Windows 客户端")
        app._device_changed()
    finally:
        release.set()
    finish_next(app, "enable-logs")
    assert not app.log_setup_busy and app.start_button.instate(["!disabled"])
    assert used == [("mumu", 3)]
    assert "MuMu #3 · 配置完成" in app.log_text.get("1.0", "end")


def test_arena_progress_read_uses_bound_device_root(console, monkeypatch, tmp_path):
    app = console
    app.config_data.arena_task_id = "same-task"
    app.backend_var.set("MuMu 模拟器")
    app.instance_var.set("2 · 第二台")
    monkeypatch.setattr(backend, "arena_data_root", lambda c: tmp_path / f"{c.backend}-{c.mumu_index}")
    monkeypatch.setattr("lushi.arena_task.read_task_progress", lambda task, root: (task, root))
    assert app._ticket_progress() == ("same-task", tmp_path / "mumu-2")


def test_mumu_observation_preserves_controller_window_and_requests_read_only(console, monkeypatch):
    app = console
    runs = []

    class FakeEngine:
        def __init__(self, config, *, emit):
            self.config = config

        def run(self, *, observe):
            runs.append((self.config.backend, self.config.mumu_index, observe))

    app.backend_var.set("MuMu 模拟器")
    app.instance_var.set("3 · 安卓设备")
    monkeypatch.setattr("lushi.engine.Engine", FakeEngine)
    monkeypatch.setattr(Config, "save", lambda self: None)
    monkeypatch.setattr(app, "iconify", lambda: pytest.fail("模拟器模式应保持控制台可见"))
    app._start(observe=True)
    app.worker.join(3)
    assert runs == [("mumu", 3, True)]
    assert "MuMu #3 · 只读观察" in app.badge_var.get()
    assert app.events.get(timeout=3)["event"] == "_worker_done"
