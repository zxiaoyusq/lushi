"""Native, local control surface. All Tk access stays on the main thread."""
from __future__ import annotations

from dataclasses import fields, replace
from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import traceback
import uuid

from . import __version__
from .config import Config, DATA, ROOT, decks, decks_for_mode, in_schedule
from .licensing import LicenseError, LicenseManager


BG = "#10151b"
PANEL = "#19212b"
FIELD = "#111922"
LINE = "#2a3745"
INK = "#eff3f7"
MUTED = "#93a3b5"
GOLD = "#eac478"
GREEN = "#7dd7ad"
RED = "#ef9b9b"
FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"

MODE_LABELS = {"休闲对战": "casual", "标准天梯": "standard", "狂野天梯": "wild", "普通竞技场": "arena"}
BACKEND_LABELS = ({"macOS 客户端": "macos"} if sys.platform == "darwin"
                  else {"Windows 客户端": "windows", "MuMu 模拟器": "mumu"})
STRATEGY_LABELS = {"快攻 · 节奏与斩杀": "aggro", "均衡 · 场面优先": "balanced"}
PHASE_LABELS = {
    "idle": "等待开始", "starting": "准备运行", "countdown": "启动倒计时",
    "menu": "选择模式", "deck": "选择卡组", "queue": "正在匹配",
    "matchmaking": "正在匹配", "mulligan": "起手换牌", "playing": "对局进行中",
    "my_turn": "我方回合", "opponent_turn": "等待对手", "waiting": "等待游戏",
    "paused": "已暂停输入", "result": "对局结算", "complete": "任务完成",
    "stopped": "已停止", "error": "需要处理", "observing": "只读观察",
    "finished": "任务完成",
}


def ticket_task_settings(config, *, enabled, count, progress=None, new_task=False):
    """Keep a saved task identity unless the user explicitly starts a new budget."""
    task_id = getattr(config, "arena_task_id", "")
    if not enabled:
        if progress and progress.get("pending"):
            raise ValueError("当前通票任务仍有待确认入场，请先续跑核对，不能切换为按局数运行。")
        return {"arena_ticket_goal": 0, "arena_task_id": task_id}
    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError("按通票目标运行时，通票数量应为 1–10。")
    if new_task and progress and progress.get("pending"):
        raise ValueError("旧任务仍有待确认入场，请先续跑核对；不能新建任务重复用票。")
    target = progress.get("target", 0) if progress else getattr(config, "arena_ticket_goal", 0)
    if task_id and target and target != count and not new_task:
        raise ValueError(f"当前通票任务目标为 {target} 张。修改目标需点击“新建通票任务”。")
    return {"arena_ticket_goal": count,
            "arena_task_id": uuid.uuid4().hex if new_task or not task_id else task_id}


def ticket_progress_text(progress, target=0):
    if not progress:
        return f"通票目标 {target} 张 · 开始后核对进度" if target else "尚未启用通票目标"
    suffix = " · 已完成全部轮次" if progress.get("completed") else (
        " · 有入场待确认，确认前不会再用票" if progress.get("pending") else " · 续跑保留进度")
    return f"已确认使用 {progress['confirmed']} / {progress['target']} 张通票" + suffix


class App(tk.Tk):
    def __init__(self, *, smoke=False):
        super().__init__()
        self.title(f"炉石本地托管 · {__version__}")
        # Geometry is in physical pixels under PMv2, while Tk point fonts scale with
        # DPI. Reserve the same usable log area at 100%, 125% and higher settings.
        dpi_scale = max(1.0, self.winfo_fpixels("1i") / 96.0)
        available_width = max(700, self.winfo_screenwidth() - 80)
        available_height = max(600, self.winfo_screenheight() - 110)
        width = min(round(1080 * dpi_scale), available_width)
        height = min(round(860 * dpi_scale), available_height)
        self.geometry(f"{width}x{height}")
        self.minsize(min(round(900 * dpi_scale), available_width),
                     min(round(760 * dpi_scale), available_height))
        self.configure(bg=BG)
        self.option_add("*Font", (FONT, 10))
        self.option_add("*TCombobox*Listbox.background", FIELD)
        self.option_add("*TCombobox*Listbox.foreground", INK)
        self.option_add("*TCombobox*Listbox.selectBackground", "#4b4433")
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<F8>", lambda _: self._stop())
        self._smoke = smoke
        self.events: queue.Queue = queue.Queue()
        self.engine = None
        self.worker: threading.Thread | None = None
        self.running = False
        self.observe = False
        self.closing = False
        self.managed = False
        self.schedule_window = None
        self.schedule_started = None
        self.last_snapshot = {}
        self.started_at = 0.0
        self.log_lines = 0
        self.controls: list[tuple[tk.Widget, str]] = []
        self.load_error = ""
        self.license_manager = LicenseManager()
        self.license_busy = False
        self._device_jobs = {}
        self._device_generation = 0
        self._active_device_key = None
        self.log_setup_busy = False
        try:
            self.config_data = Config.load()
        except Exception as exc:
            self.config_data = Config()
            self.load_error = f"配置文件读取失败：{exc}。请检查设置后重新保存。"
        self._styles()
        self._variables()
        self._build()
        self._show_license(self.license_manager.status())
        self._device_changed()
        if sys.platform == "darwin" and not smoke:
            self._refresh_mac_permissions()
            self.bind("<Activate>", self._mac_activated, add=True)
        self._log("控制台已就绪。" + self._ready_message())
        self._log(self._focus_message())
        if self.load_error:
            self._log(self.load_error, "error")
        self.after(150, self._drain)
        self.after(1000, self._tick)
        if not self._smoke:
            self.after_idle(self._check_license_refresh)

    def _styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=INK, font=(FONT, 10))
        style.configure("TEntry", fieldbackground=FIELD, foreground=INK, bordercolor=LINE,
                        lightcolor=LINE, darkcolor=LINE, insertcolor=INK, padding=8)
        style.map("TEntry", fieldbackground=[("disabled", PANEL)], foreground=[("disabled", MUTED)])
        style.configure("TCombobox", fieldbackground=FIELD, background=LINE, foreground=INK,
                        arrowcolor=GOLD, bordercolor=LINE, padding=8)
        style.map("TCombobox", fieldbackground=[("readonly", FIELD), ("disabled", PANEL)],
                  foreground=[("readonly", INK), ("disabled", MUTED)],
                  selectbackground=[("readonly", FIELD)], selectforeground=[("readonly", INK)])
        style.configure("TButton", background=LINE, foreground=INK, borderwidth=0, padding=(16, 10),
                        font=(FONT, 10, "bold"))
        style.map("TButton", background=[("active", "#394a5e"), ("disabled", PANEL)],
                  foreground=[("disabled", "#5f6f7f")])
        style.configure("Gold.TButton", background=GOLD, foreground="#292216", padding=(20, 12))
        style.map("Gold.TButton", background=[("active", "#ffdc95"), ("disabled", LINE)],
                  foreground=[("disabled", MUTED)])
        style.configure("Stop.TButton", background="#422c33", foreground=RED)
        style.map("Stop.TButton", background=[("active", "#583840"), ("disabled", PANEL)])
        style.configure("Compact.TButton", padding=(12, 5), font=(FONT, 9))
        style.configure("TCheckbutton", background=PANEL, foreground=INK, font=(FONT, 10),
                        indicatorbackground=FIELD, indicatorforeground=GOLD, padding=3)
        style.map("TCheckbutton", background=[("active", PANEL)])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 8, 0, 0))
        style.configure("TNotebook.Tab", background=BG, foreground=MUTED, padding=(24, 10),
                        font=(FONT, 10, "bold"), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", GOLD)])
        style.configure("Vertical.TScrollbar", background=LINE, troughcolor=PANEL, borderwidth=0,
                        arrowcolor=MUTED)

    def _variables(self):
        c = self.config_data
        self.path_var = tk.StringVar(value=c.install_dir)
        self.backend_var = tk.StringVar(value=next((k for k, v in BACKEND_LABELS.items() if v == c.backend),
                                                   next(iter(BACKEND_LABELS))))
        self.mumu_dir_var = tk.StringVar(value=c.mumu_dir)
        self.instance_var = tk.StringVar(value=str(c.mumu_index))
        self._instance_chosen = c.backend == "mumu" or c.mumu_index != 0
        self.device_status_var = tk.StringVar()
        self.directory_label_var = tk.StringVar()
        self.deck_var = tk.StringVar(value=c.deck_name)
        mode = getattr(c, "mode", "casual")
        self.mode_var = tk.StringVar(value=next((k for k, v in MODE_LABELS.items() if v == mode), "休闲对战"))
        self.strategy_var = tk.StringVar(value=next((k for k, v in STRATEGY_LABELS.items() if v == c.strategy),
                                                   "快攻 · 节奏与斩杀"))
        self._constructed_strategy = self.strategy_var.get()
        self._arena_mode = False
        self.games_var = tk.StringVar(value=str(c.max_games))
        self.minutes_var = tk.StringVar(value=str(c.max_minutes))
        self.delay_var = tk.StringVar(value=str(c.action_delay))
        self.auto_focus_var = tk.BooleanVar(value=getattr(c, "auto_focus", False))
        self.focus_hint_var = tk.StringVar()
        self.focus_help_var = tk.StringVar()
        self._focus_changed()
        self.arena_entries_var = tk.StringVar(value=str(getattr(c, "arena_ticket_goal", 0)
                                                       or getattr(c, "arena_entries", 1)))
        self.arena_goal_var = tk.BooleanVar(value=getattr(c, "arena_ticket_goal", 0) > 0)
        self.arena_progress_var = tk.StringVar(value="尚未启用通票目标")
        self._new_ticket_task_requested = False
        self.games_title_var = tk.StringVar(value="已完成 / 目标局数")
        self.schedule_start_var = tk.StringVar(value=c.schedule_start)
        self.schedule_end_var = tk.StringVar(value=c.schedule_end)
        self.schedule_enabled_var = tk.BooleanVar(value=c.schedule_enabled)
        self.phase_var = tk.StringVar(value="等待开始")
        self.message_var = tk.StringVar(value=self._ready_message())
        self.badge_var = tk.StringVar(value="● 本地运行")
        self.schedule_var = tk.StringVar(value="托管未启用")
        self.deck_info_var = tk.StringVar(value="读取本机卡组列表…")
        self.stats_vars = {name: tk.StringVar(value=value) for name, value in
                           (("games", "0 / 1"), ("wins", "—"), ("elapsed", "00:00"), ("actions", "0"))}
        self.board_var = tk.StringVar(value="尚未进入对局")
        self.hand_var = tk.StringVar(value="读取到对局后，这里显示手牌名称与当前决策。")
        self.license_code_var = tk.StringVar(value="")
        self.license_status_var = tk.StringVar(value="读取授权状态…")
        self.license_detail_var = tk.StringVar(value="")
        self.license_device_var = tk.StringVar(value="")
        self.license_expiry_var = tk.StringVar(value="—")
        self.license_lease_var = tk.StringVar(value="—")
        self.license_plan_var = tk.StringVar(value="—")
        self.license_service_var = tk.StringVar(value="")

    def _label(self, parent, text=None, *, var=None, size=10, color=INK, bold=False, bg=PANEL, **kwargs):
        label = tk.Label(parent, text=text, textvariable=var, bg=bg, fg=color,
                         font=(FONT, size, "bold" if bold else "normal"), anchor=kwargs.pop("anchor", "w"), **kwargs)
        return label

    def _panel(self, parent, **kwargs):
        return tk.Frame(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1, **kwargs)

    def _build(self):
        container = tk.Frame(self, bg=BG)
        container.pack(fill="both", expand=True, padx=26, pady=16)
        header = tk.Frame(container, bg=BG)
        header.pack(fill="x", pady=(0, 10))
        self._label(header, "炉石 / LOCAL PILOT", size=10, color=GOLD, bold=True, bg=BG).pack(anchor="w")
        title = tk.Frame(header, bg=BG)
        title.pack(fill="x", pady=(4, 0))
        self._label(title, "把每一步，落在牌桌上。", size=21, bold=True, bg=BG).pack(side="left")
        ttk.Button(title, textvariable=self.license_status_var, style="Compact.TButton",
                   command=lambda: self.tabs.select(self.authorization_tab)).pack(side="right", padx=(14, 0))
        self._label(title, var=self.badge_var, size=10, color=GREEN, bg=BG).pack(side="right")
        self._label(header, "休闲 / 标准 / 普通竞技场 · 本地认牌与决策 · 运行记录可追溯", color=MUTED, bg=BG).pack(anchor="w", pady=(5, 0))

        status = self._panel(container)
        status.pack(fill="x", pady=(0, 12))
        status_body = tk.Frame(status, bg=PANEL)
        status_body.pack(fill="x", padx=18, pady=10)
        status_text = tk.Frame(status_body, bg=PANEL)
        status_text.pack(side="left", fill="x", expand=True)
        self._label(status_text, var=self.phase_var, size=15, color=GOLD, bold=True).pack(anchor="w")
        self.message_label = self._label(status_text, var=self.message_var, color=MUTED, wraplength=600,
                                        justify="left")
        self.message_label.pack(anchor="w", pady=(5, 0))
        self._label(status_body, var=self.focus_hint_var, size=10, color=MUTED,
                    justify="right", anchor="e").pack(side="right", padx=(16, 0))

        stats = tk.Frame(container, bg=BG)
        stats.pack(fill="x", pady=(0, 6))
        for index, (key, label) in enumerate((("games", "已完成 / 目标局数"), ("wins", "本次胜率"),
                                             ("elapsed", "本次运行时长"), ("actions", "已执行动作"))):
            stats.columnconfigure(index, weight=1, uniform="stat")
            card = self._panel(stats)
            card.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 5, 0 if index == 3 else 5))
            self._label(card, label if key != "games" else None,
                        var=self.games_title_var if key == "games" else None,
                        color=MUTED, size=9).pack(anchor="w", padx=16, pady=(9, 3))
            self._label(card, var=self.stats_vars[key], size=20, bold=True,
                        color=GOLD if key == "wins" else INK).pack(anchor="w", padx=16, pady=(0, 9))

        self.tabs = ttk.Notebook(container)
        overview = tk.Frame(self.tabs, bg=PANEL)
        settings = tk.Frame(self.tabs, bg=PANEL)
        battle = tk.Frame(self.tabs, bg=PANEL)
        self.authorization_tab = tk.Frame(self.tabs, bg=PANEL)
        self.tabs.add(overview, text="运行控制")
        self.tabs.add(settings, text="设置与托管")
        self.tabs.add(battle, text="实时战局")
        self.tabs.add(self.authorization_tab, text="授权激活")
        self._build_overview(overview)
        self._build_settings(settings)
        self._build_battle(battle)
        self._build_authorization(self.authorization_tab)
        footer = tk.Frame(container, bg=BG)
        # Reserve the footer before giving the notebook the remaining space.
        footer.pack(side="bottom", fill="x", pady=(9, 0))
        self._label(footer, "LOCAL ONLY  /  无需模型 API", size=8, color=MUTED, bg=BG).pack(side="left")
        self._label(footer, f"v{__version__} · 基础策略验证版", size=8, color=MUTED, bg=BG).pack(side="right")
        self.tabs.pack(fill="both", expand=True)

    def _field(self, parent, label, variable, *, values=None, row=0, column=0, width=20):
        body = tk.Frame(parent, bg=PANEL)
        body.grid(row=row, column=column, sticky="ew", padx=(0, 12), pady=(0, 11))
        self._label(body, label, size=9, color=MUTED).pack(anchor="w", pady=(0, 5))
        if values is None:
            control = ttk.Entry(body, textvariable=variable, width=width)
            normal = "normal"
        else:
            control = ttk.Combobox(body, textvariable=variable, values=list(values), state="readonly", width=width)
            normal = "readonly"
        control.pack(fill="x")
        self.controls.append((control, normal))
        return control

    def _build_overview(self, parent):
        body = tk.Frame(parent, bg=PANEL)
        body.pack(fill="both", expand=True, padx=18, pady=16)
        fields_frame = tk.Frame(body, bg=PANEL)
        fields_frame.pack(fill="x")
        for i, weight in enumerate((1, 1, 2, 1)):
            fields_frame.columnconfigure(i, weight=weight)
        device_combo = self._field(fields_frame, "运行设备", self.backend_var, values=BACKEND_LABELS, width=14)
        device_combo.bind("<<ComboboxSelected>>", lambda _: self._device_changed())
        mode_combo = self._field(fields_frame, "对战模式", self.mode_var, values=MODE_LABELS, column=1, width=12)
        mode_combo.bind("<<ComboboxSelected>>", lambda _: self._mode_changed())
        self.deck_combo = self._field(fields_frame, "卡组名称（可输入）", self.deck_var, values=[], column=2)
        self.deck_combo.configure(state="normal")
        self.controls[-1] = (self.deck_combo, "normal")
        self.arena_entries_entry = self._field(fields_frame, "通票数量（上限 / 目标）", self.arena_entries_var, column=2)
        self.arena_entries_entry.master.grid_remove()
        self.games_entry = self._field(fields_frame, "本次局数", self.games_var, column=3, width=9)
        self.arena_goal_row = tk.Frame(body, bg=PANEL)
        self.arena_goal_row.pack(fill="x", pady=(0, 8))
        goal_check = ttk.Checkbutton(self.arena_goal_row, text="按通票目标完成", variable=self.arena_goal_var,
                                     command=self._mode_changed)
        goal_check.pack(side="left")
        self.new_ticket_task_button = ttk.Button(self.arena_goal_row, text="新建通票任务",
                                                 style="Compact.TButton", command=self._new_ticket_task)
        self.new_ticket_task_button.pack(side="right")
        self.controls.extend(((goal_check, "normal"), (self.new_ticket_task_button, "normal")))
        self.arena_progress_label = self._label(body, var=self.arena_progress_var, color=GOLD, size=9,
                                                wraplength=900, justify="left")
        self.arena_progress_label.pack(anchor="w", pady=(0, 7))
        self.deck_info_label = self._label(body, var=self.deck_info_var, color=MUTED, size=9,
                                          wraplength=900, justify="left")
        self.deck_info_label.pack(anchor="w", pady=(0, 12))
        actions = tk.Frame(body, bg=PANEL)
        actions.pack(fill="x")
        self.start_button = ttk.Button(actions, text="▶  开始对战", style="Gold.TButton", command=self._start)
        self.start_button.pack(side="left", padx=(0, 9))
        self.observe_button = ttk.Button(actions, text="只读观察", command=lambda: self._start(observe=True))
        self.observe_button.pack(side="left", padx=(0, 9))
        self.stop_button = ttk.Button(actions, text="■  停止", style="Stop.TButton", command=self._stop, state="disabled")
        self.stop_button.pack(side="left", padx=(0, 9))
        if sys.platform == "darwin":
            test = ttk.Button(actions, text="测试点击（仅大厅）  ⌘4", command=lambda: self._start(click_test=True))
            test.pack(side="left", padx=(0, 9))
            self.controls.append((test, "normal"))
            self.bind("<Command-Key-4>", lambda event: test.invoke())
        self.refresh_button = ttk.Button(actions, text="刷新卡组", command=self._refresh_decks)
        self.refresh_button.pack(side="right")
        self.controls.append((self.refresh_button, "normal"))
        ttk.Button(actions, text="职业策略库", command=self._open_strategy_library).pack(side="right", padx=8)
        self._label(body, var=self.focus_help_var, size=9, wraplength=900, justify="left",
                    color=MUTED).pack(anchor="w", pady=(10, 12))
        if sys.platform == "darwin":
            from .mac_driver import MAC_PERMISSIONS
            access = tk.Frame(body, bg=PANEL)
            access.pack(fill="x", pady=(0, 10))
            self._label(access, "系统权限", bold=True).pack(side="left")
            self.mac_permission_buttons = {}
            for index, (key, (label, _, _)) in enumerate(MAC_PERMISSIONS.items(), start=1):
                button = ttk.Button(access, style="Compact.TButton", text=label,
                                    command=lambda name=key: self._request_mac_permission(name))
                button.pack(side="left", padx=(9, 0))
                self.mac_permission_buttons[key] = button
                self.bind(f"<Command-Key-{index}>", lambda event, name=key: self._request_mac_permission(name))
            self.mac_permission_label = self._label(access, size=9, color=GOLD)
            self.mac_permission_label.pack(side="left", padx=(12, 0))
        log_header = tk.Frame(body, bg=PANEL)
        log_header.pack(fill="x", pady=(0, 6))
        self._label(log_header, "执行记录", bold=True).pack(side="left")
        ttk.Button(log_header, text="打开记录目录", style="Compact.TButton", command=self._open_records).pack(side="right")
        log_box = tk.Frame(body, bg=FIELD)
        log_box.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_box, bg=FIELD, fg="#bac8d6", insertbackground=INK,
                                relief="flat", font=(FONT, 9), wrap="word", height=7,
                                padx=12, pady=10, state="disabled", selectbackground="#3b4b5e")
        scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.tag_configure("error", foreground=RED)
        self.log_text.tag_configure("success", foreground=GREEN)

    def _build_settings(self, parent):
        canvas = tk.Canvas(parent, bg=PANEL, highlightthickness=0)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(canvas, bg=PANEL, padx=18, pady=16)
        window = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
        def wheel(event):
            if str(event.widget).startswith(str(canvas)) and body.winfo_height() > canvas.winfo_height():
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        self.bind("<MouseWheel>", wheel, add=True)
        device_row = tk.Frame(body, bg=PANEL)
        device_row.pack(fill="x")
        device_row.columnconfigure(1, weight=1)
        device_combo = self._field(device_row, "运行设备", self.backend_var, values=BACKEND_LABELS, width=16)
        device_combo.bind("<<ComboboxSelected>>", lambda _: self._device_changed())
        self.instance_combo = self._field(device_row, "运行中的 MuMu 实例", self.instance_var,
                                          values=[], column=1, width=22)
        self.instance_combo.bind("<<ComboboxSelected>>", lambda _: self._select_instance())
        self.detect_button = ttk.Button(device_row, text="检测模拟器", command=self._detect_instances)
        self.detect_button.grid(row=0, column=2, pady=(12, 0))
        self.controls.append((self.detect_button, "normal"))
        install = tk.Frame(body, bg=PANEL)
        install.pack(fill="x", pady=(0, 12))
        self.device_status_label = self._label(install, var=self.device_status_var, color=MUTED,
                                              size=9, wraplength=880, justify="left")
        self._label(install, var=self.directory_label_var, size=9, color=MUTED).pack(anchor="w", pady=(0, 5))
        row = tk.Frame(install, bg=PANEL)
        row.pack(fill="x")
        self.install_entry = ttk.Entry(row, textvariable=self.path_var)
        self.install_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        def directory_edited(_):
            if not self.running and self._device_key(self._device_config()) != self._active_device_key:
                self._device_changed()
        self.install_entry.bind("<Return>", directory_edited)
        self.install_entry.bind("<FocusOut>", directory_edited)
        self.controls.append((self.install_entry, "normal"))
        browse = ttk.Button(row, text="选择目录", command=self._browse)
        browse.pack(side="right")
        self.controls.append((browse, "normal"))
        fields_frame = tk.Frame(body, bg=PANEL)
        fields_frame.pack(fill="x")
        for i in range(4): fields_frame.columnconfigure(i, weight=1)
        self.strategy_combo = self._field(fields_frame, "未匹配卡表时的打法", self.strategy_var, values=STRATEGY_LABELS, column=0)
        self.minutes_entry = self._field(fields_frame, "最长运行（分钟）", self.minutes_var, column=1, width=10)
        self._field(fields_frame, "动作间隔（秒）", self.delay_var, column=2, width=10)
        self._field(fields_frame, "通票数量（上限 / 目标）", self.arena_entries_var, column=3, width=10)
        self._label(body, "竞技场上限为 0 时只续打已有轮次；仅使用现有通票，不购买金币或现金通票。",
                    color=MUTED, size=9).pack(anchor="w", pady=(0, 7))
        focus_check = ttk.Checkbutton(body, text="自动恢复炉石前台（F8停止）", variable=self.auto_focus_var,
                                      command=self._focus_changed)
        focus_check.pack(anchor="w", pady=(4, 4))
        self.controls.append((focus_check, "normal"))
        self._label(body, var=self.focus_help_var,
                    color=MUTED, size=9, wraplength=900, justify="left").pack(anchor="w", pady=(0, 7))
        tk.Frame(body, height=1, bg=LINE).pack(fill="x", pady=(6, 13))
        schedule_row = tk.Frame(body, bg=PANEL)
        schedule_row.pack(fill="x")
        check = ttk.Checkbutton(schedule_row, text="按本机时间运行指定时段", variable=self.schedule_enabled_var)
        check.pack(side="left")
        self.controls.append((check, "normal"))
        self._label(schedule_row, var=self.schedule_var, size=9, color=GREEN).pack(side="right")
        times = tk.Frame(body, bg=PANEL)
        times.pack(fill="x", pady=(8, 0))
        self._field(times, "开始 HH:MM", self.schedule_start_var, column=0, width=12)
        self._field(times, "结束 HH:MM", self.schedule_end_var, column=1, width=12)
        self.manage_button = ttk.Button(times, text="启用托管", command=self._toggle_managed)
        self.manage_button.grid(row=0, column=2, padx=(14, 0), pady=(12, 0))
        self._label(body, "支持跨午夜时段；起止相同表示全天。每个时段完成所设局数后等待下个时段。",
                    color=MUTED, size=9).pack(anchor="w", pady=(0, 12))
        bottom = tk.Frame(body, bg=PANEL)
        bottom.pack(fill="x")
        self.save_button = ttk.Button(bottom, text="保存设置", style="Gold.TButton", command=self._save)
        self.save_button.pack(side="left", padx=(0, 10))
        self.controls.append((self.save_button, "normal"))
        self.log_button = ttk.Button(bottom, text="启用游戏日志", command=self._enable_logs)
        self.log_button.pack(side="left")
        self.controls.append((self.log_button, "normal"))
        self._label(body, "首次启用游戏日志后，请重启所选设备上的炉石。", size=9,
                    color=MUTED).pack(anchor="w", pady=(10, 0))

    def _build_battle(self, parent):
        body = tk.Frame(parent, bg=PANEL)
        body.pack(fill="both", expand=True, padx=20, pady=18)
        self._label(body, var=self.board_var, size=16, color=GOLD, bold=True).pack(anchor="w", pady=(0, 12))
        self._label(body, "手牌与最新动作", color=MUTED, size=9).pack(anchor="w", pady=(0, 7))
        self._label(body, var=self.hand_var, wraplength=880, justify="left").pack(anchor="w", fill="x", pady=(0, 15))
        self.details_text = tk.Text(body, bg=FIELD, fg="#bac8d6", relief="flat", wrap="word",
                                   font=(FONT, 10), padx=14, pady=14, height=8, state="disabled")
        self.details_text.pack(fill="both", expand=True)

    def _build_authorization(self, parent):
        body = tk.Frame(parent, bg=PANEL)
        body.pack(fill="both", expand=True, padx=20, pady=18)
        self.license_status_label = self._label(body, var=self.license_status_var, size=16, color=GOLD, bold=True)
        self.license_status_label.pack(anchor="w", pady=(0, 6))
        self._label(body, var=self.license_detail_var, color=MUTED, wraplength=1000,
                    justify="left").pack(anchor="w", fill="x", pady=(0, 13))
        info = tk.Frame(body, bg=PANEL)
        info.pack(fill="x", pady=(0, 14))
        for column, (title, variable) in enumerate((("授权方案", self.license_plan_var),
                                                   ("授权有效期至", self.license_expiry_var),
                                                   ("本机离线可用至", self.license_lease_var))):
            info.columnconfigure(column, weight=1)
            frame = tk.Frame(info, bg=PANEL)
            frame.grid(row=0, column=column, sticky="ew", padx=(0, 14))
            self._label(frame, title, size=9, color=MUTED).pack(anchor="w", pady=(0, 4))
            self._label(frame, var=variable).pack(anchor="w")
        self._label(body, "当前设备编号", size=9, color=MUTED).pack(anchor="w", pady=(0, 4))
        device_row = tk.Frame(body, bg=PANEL)
        device_row.pack(fill="x", pady=(0, 14))
        ttk.Entry(device_row, textvariable=self.license_device_var, state="readonly").pack(side="left", fill="x", expand=True, padx=(0, 9))
        ttk.Button(device_row, text="复制编号", style="Compact.TButton", command=self._copy_device).pack(side="right")
        self.license_import_button = ttk.Button(body, text="导入离线授权", style="Gold.TButton",
                                                command=lambda: self._license_action("import"))
        self.license_import_button.pack(anchor="w", pady=(0, 6))
        self._label(body, "把设备编号发给发行方，收到 .lushi-license 文件后导入。", color=MUTED, size=9,
                    wraplength=1000, justify="left").pack(anchor="w", pady=(0, 13))
        self._label(body, "在线激活码", size=9, color=MUTED).pack(anchor="w", pady=(0, 4))
        row = tk.Frame(body, bg=PANEL)
        row.pack(fill="x", pady=(0, 10))
        self.license_entry = ttk.Entry(row, textvariable=self.license_code_var, show="•")
        self.license_entry.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.license_activate_button = ttk.Button(row, text="激活本机", style="Gold.TButton",
                                                 command=lambda: self._license_action("activate"))
        self.license_activate_button.pack(side="left", padx=(0, 9))
        self.license_refresh_button = ttk.Button(row, text="联网刷新", command=lambda: self._license_action("refresh"))
        self.license_refresh_button.pack(side="left")
        self.license_actions = (self.license_entry, self.license_activate_button, self.license_refresh_button,
                                self.license_import_button)
        for widget in self.license_actions:
            self.controls.append((widget, "normal"))
        self._label(body, var=self.license_service_var, color=MUTED, size=9,
                    wraplength=1000, justify="left").pack(anchor="w")

    def _copy_device(self):
        if self.license_device_var.get():
            self.clipboard_clear()
            self.clipboard_append(self.license_device_var.get())
            self.license_detail_var.set("设备编号已复制。可提供给发行方处理设备授权。")

    def _show_license(self, status):
        valid = bool(status.get("valid"))
        expiry_labels = {"LEASE_EXPIRED": "旧版授权待升级", "LICENSE_EXPIRED": "授权已到期"}
        self.license_status_var.set("授权有效" if valid else expiry_labels.get(status.get("code"), "需要激活 / 刷新"))
        self.license_status_label.configure(fg=GREEN if valid else GOLD)
        self.license_detail_var.set(status.get("warning") or status.get("message", ""))
        self.license_device_var.set(status.get("device_id", ""))
        self.license_plan_var.set(status.get("plan") or "—")
        def stamp(value):
            try: return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S") if value else "—"
            except (ValueError, OverflowError, OSError, TypeError): return "—"
        self.license_expiry_var.set(stamp(status.get("license_expires_at")))
        self.license_lease_var.set(stamp(status.get("expires_at")))
        if status.get("configured"):
            self.license_service_var.set("在线激活服务 " + status.get("server_url", ""))
        else:
            self.license_service_var.set("此安装包需要发行方提供 license-config.json（仅服务地址和公钥）。观察与诊断功能仍可使用。")

    def _check_license_refresh(self):
        if self.closing:
            return
        self.after(60_000, self._check_license_refresh)
        if self.running or self.license_busy:
            return
        status = self.license_manager.status()
        self._show_license(status)
        if status.get("lease_version") == 1 and (status.get("valid") or status.get("code") == "LEASE_EXPIRED"):
            self._license_action("auto_refresh")

    def _license_action(self, action):
        if self.license_busy or self.running:
            return
        path = None
        if action == "import":
            chosen = filedialog.askopenfilename(parent=self, title="选择离线授权文件",
                                                filetypes=[("炉石本地托管授权", "*.lushi-license")])
            if not chosen or self.license_busy or self.running or self.closing:
                return
            path = Path(chosen)
        code = ""
        if action == "activate":
            code = self.license_code_var.get().strip()
            self.license_code_var.set("")
        self.license_busy = True
        for widget in (self.start_button, *self.license_actions):
            widget.configure(state="disabled")
        self.license_detail_var.set("正在校验离线授权…" if path else "正在连接授权服务…")
        def worker():
            message = ""
            try:
                if path:
                    self.license_manager.import_offline(path)
                elif action == "activate":
                    self.license_manager.activate(code)
                else:
                    self.license_manager.refresh_if_needed(force=action == "refresh")
            except LicenseError as exc:
                message = str(exc)
            except Exception:
                # Arbitrary transport exceptions must not leak the submitted code.
                message = "授权处理失败，请稍后重试或联系发行方。"
            status = self.license_manager.status()
            if message: status["message"] = message
            self.events.put({"event": "_license_done", "action": action, "status": status, "message": message})
        threading.Thread(target=worker, daemon=True, name="license-request").start()

    def _finish_license_action(self, event):
        self.license_busy = False
        status = event["status"]
        message = event.get("message")
        self._show_license(status)
        if message:
            self.license_detail_var.set(message)
        for widget in self.license_actions:
            widget.configure(state="disabled" if self.running else "normal")
        self._update_log_setup_controls()

        if event.get("action") != "import" or self.closing:
            return
        if message or not status.get("valid"):
            title = "离线授权导入失败"
            detail = message or status.get("message") or "请检查授权文件后重试。"
            show_result = messagebox.showerror
        else:
            title = "离线授权导入成功"
            detail = f"本机授权有效至 {self.license_expiry_var.get()}。"
            show_result = messagebox.showinfo
        self.license_detail_var.set(f"{title}。{detail}")
        show_result(title, title, detail=detail, parent=self)

    def _ready_message(self):
        if self.mode_var.get() == "普通竞技场":
            return "普通竞技场按职业和本轮已选卡牌调整选牌与打法。"
        if self.mode_var.get() == "标准天梯":
            return "选择标准卡组，启动标准天梯对战。"
        if self.mode_var.get() == "狂野天梯":
            return "选择狂野卡组，按本方职业和实际狂野卡表匹配打法。"
        return "选择卡组，启动休闲对战。"

    def _focus_message(self):
        if self.backend_var.get() == "MuMu 模拟器":
            focus = "切换安卓应用后会自动切回炉石" if self.auto_focus_var.get() else "切换安卓应用会暂停，返回炉石后继续"
            return f"{focus}。可继续使用 Windows 桌面。按 F8 停止，观察模式只读。"
        if self.auto_focus_var.get():
            return "已开启自动恢复炉石前台：切出后会自动切回；按 F8 停止。只读观察不切换窗口。"
        return "运行后 F8 急停；切出炉石会暂停鼠标输入，返回游戏后继续。"

    def _focus_changed(self):
        mumu = self.backend_var.get() == "MuMu 模拟器"
        if self.running and self.observe:
            hint = "只读观察"
        elif self.auto_focus_var.get():
            hint = "自动恢复安卓炉石前台" if mumu else "自动恢复炉石前台"
        else:
            hint = "切换安卓应用暂停" if mumu else "切出游戏暂停输入"
        self.focus_hint_var.set("F8  停止\n" + hint)
        self.focus_help_var.set(("" if mumu else "开始后控制台会最小化。") + self._focus_message())

    def _ticket_progress(self):
        task_id = getattr(self.config_data, "arena_task_id", "")
        if not task_id:
            return None
        from .arena_task import read_task_progress
        from .backend import arena_data_root
        return read_task_progress(task_id, arena_data_root(self._device_config()))

    def _new_ticket_task(self):
        if self.running:
            return
        previous = self.arena_goal_var.get()
        self.arena_goal_var.set(True)
        self._new_ticket_task_requested = True
        try:
            if not self._save(quiet=True):
                self.arena_goal_var.set(previous)
                return
            self.last_snapshot.pop("arena_tickets", None)
            self._log(f"已新建通票任务 · 目标 {self.config_data.arena_ticket_goal} 张；点击开始后运行。", "success")
        finally:
            self._new_ticket_task_requested = False
            self._mode_changed()

    def _show_games(self, games):
        goal = self.config_data.mode == "arena" and getattr(self.config_data, "arena_ticket_goal", 0) > 0
        self.games_title_var.set("本次已完成对局" if goal else "已完成 / 目标局数")
        self.stats_vars["games"].set(f"{games} 局" if goal else f"{games} / {self.config_data.max_games}")

    def _mode_changed(self, *, refresh=True):
        arena = self.mode_var.get() == "普通竞技场"
        goal = arena and self.arena_goal_var.get()
        if arena:
            self.deck_combo.master.grid_remove()
            self.arena_entries_entry.master.grid()
            self.arena_goal_row.pack(fill="x", pady=(0, 8), before=self.deck_info_label)
            self.arena_progress_label.pack(anchor="w", pady=(0, 7), before=self.deck_info_label)
            self.refresh_button.pack_forget()
            if not self._arena_mode:
                self._constructed_strategy = self.strategy_var.get()
            self.strategy_var.set(next(k for k, v in STRATEGY_LABELS.items() if v == "balanced"))
            if goal:
                self.deck_info_var.set("先续打已有轮次，再使用目标数量的现有通票，完成最后一轮后停止。10 张通票不等于 10 局；此模式不按局数或分钟数停止，F8 仍可停止。")
                try:
                    progress = self._ticket_progress()
                    self.arena_progress_var.set(ticket_progress_text(progress, int(self.arena_entries_var.get())))
                except (ValueError, OSError) as exc:
                    self.arena_progress_var.set("通票任务需要处理：" + str(exc))
            else:
                self.deck_info_var.set("自动选职业和卡牌，组成该轮套牌。通票上限 0 只续打已有轮次，1 可用一张现有通票新开一轮。")
                self.arena_progress_var.set("按局数运行 · 勾选上方选项可按通票目标连续完成")
        else:
            self.arena_entries_entry.master.grid_remove()
            self.arena_goal_row.pack_forget()
            self.arena_progress_label.pack_forget()
            self.deck_combo.master.grid()
            self.refresh_button.pack(side="right")
            if not self.running:
                if self._arena_mode:
                    self.strategy_var.set(self._constructed_strategy)
                if refresh:
                    self._refresh_decks(quiet=True)
        self._arena_mode = arena
        self.strategy_combo.configure(state="disabled" if arena or self.running else "readonly")
        for control in (self.games_entry, self.minutes_entry):
            control.configure(state="disabled" if goal or self.running else "normal")
        if not self.running and self.phase_var.get() == "等待开始":
            self.message_var.set(self._ready_message())

    def _read_config(self):
        try:
            values = dict(deck_name=self.deck_var.get().strip(),
                          strategy=STRATEGY_LABELS[self.strategy_var.get()], max_games=int(self.games_var.get()),
                          max_minutes=int(self.minutes_var.get()), action_delay=float(self.delay_var.get()),
                          auto_focus=self.auto_focus_var.get(),
                          schedule_enabled=self.schedule_enabled_var.get(),
                          schedule_start=self.schedule_start_var.get().strip(),
                          schedule_end=self.schedule_end_var.get().strip())
        except (ValueError, KeyError) as exc:
            raise ValueError("请检查模式、策略及数字字段。局数和分钟数需为整数。") from exc
        if "mode" in {f.name for f in fields(Config)}:
            values["mode"] = MODE_LABELS[self.mode_var.get()]
        if "arena_entries" in {f.name for f in fields(Config)}:
            try: values["arena_entries"] = int(self.arena_entries_var.get())
            except ValueError: raise ValueError("竞技场通票上限应为 0–10 的整数。") from None
        goal = values.get("mode") == "arena" and self.arena_goal_var.get()
        values.update(ticket_task_settings(self.config_data, enabled=goal,
                                            count=values.get("arena_entries", 0),
                                            progress=self._ticket_progress(),
                                            new_task=self._new_ticket_task_requested))
        c = replace(self._device_config(), **values)
        c.validate()
        return c

    def _save(self, quiet=False):
        try:
            config = self._read_config()
            config.save()
            self.config_data = config
            self._show_games(self.last_snapshot.get("games", 0))
            if not quiet: self._log("设置已保存。", "success")
            return True
        except Exception as exc:
            messagebox.showerror("设置未保存", str(exc), parent=self)
            return False

    def _browse(self):
        mumu = self.backend_var.get() == "MuMu 模拟器"
        var = self.mumu_dir_var if mumu else self.path_var
        if mumu:
            title = "选择 MuMu 模拟器安装目录"
        elif sys.platform == "darwin":
            title = "选择包含 Hearthstone.app 的炉石安装目录"
        else:
            title = "选择包含 Hearthstone.exe 的文件夹"
        path = filedialog.askdirectory(title=title, initialdir=var.get() or str(ROOT), parent=self)
        if path:
            var.set(path)
            self._device_changed()

    def _device_config(self):
        # Discovery and log setup also work before unrelated game fields are filled in.
        return replace(self.config_data, backend=BACKEND_LABELS[self.backend_var.get()],
                       install_dir=self.path_var.get().strip(), mumu_dir=self.mumu_dir_var.get().strip(),
                       mumu_index=int(self.instance_var.get().partition(" · ")[0]))

    @staticmethod
    def _device_key(config):
        if config.backend == "mumu":
            return "mumu", config.mumu_dir, config.mumu_index
        return config.backend, config.install_dir

    def _device_label(self):
        if self.backend_var.get() == "MuMu 模拟器":
            return "MuMu #" + self.instance_var.get().partition(" · ")[0]
        return self.backend_var.get()

    def _update_badge(self):
        state = "只读观察" if self.running and self.observe else "运行中" if self.running else "待机"
        self.badge_var.set(f"● {self._device_label()} · {state}")

    def _select_instance(self):
        self._instance_chosen = True
        self._device_changed(detect=False)

    def _device_changed(self, *, detect=True):
        self._device_generation += 1
        target = self._device_key(self._device_config())
        mumu = self.backend_var.get() == "MuMu 模拟器"
        self.directory_label_var.set("MuMu 安装目录（留空自动查找）" if mumu else "炉石安装目录")
        self.install_entry.configure(textvariable=self.mumu_dir_var if mumu else self.path_var)
        if mumu:
            self.instance_combo.master.grid()
            self.detect_button.grid()
            self.device_status_label.pack(anchor="w", pady=(5, 0))
            self.device_status_var.set(f"已选择 {self._device_label()}。")
        else:
            self.instance_combo.master.grid_remove()
            self.detect_button.grid_remove()
            self.device_status_label.pack_forget()
        self._update_badge()
        self._focus_changed()
        if target != self._active_device_key:
            self._active_device_key = target
            self.last_snapshot.clear()
            self.phase_var.set("等待开始")
            self._show_games(0)
            self.stats_vars["wins"].set("—")
            self.stats_vars["actions"].set("0")
            self._elapsed(0)
            self.board_var.set("尚未进入对局")
            self.hand_var.set("读取到对局后，这里显示手牌名称与当前决策。")
            self.details_text.configure(state="normal")
            self.details_text.delete("1.0", "end")
            self.details_text.configure(state="disabled")
        self.deck_combo.configure(values=())
        self.deck_info_var.set("正在检测 MuMu 模拟器…" if mumu and detect else "正在读取设备卡组…")
        self._mode_changed(refresh=not (mumu and detect))
        if mumu and detect:
            self._detect_instances()

    def _device_work(self, kind, work, finish):
        config = self._device_config()
        request = kind, self._device_generation, self._device_key(config)
        if request in self._device_jobs:
            return
        self._device_jobs[request] = finish

        def worker():
            try:
                value, error = work(config), ""
            except Exception as exc:
                value, error = None, str(exc)
            self.events.put({"event": "_device_done", "request": request, "value": value, "error": error})

        threading.Thread(target=worker, daemon=True, name="lushi-" + kind).start()

    def _finish_device_work(self, event):
        request = event["request"]
        finish = self._device_jobs.pop(request, None)
        if finish is None:
            return
        kind, generation, target = request
        if kind == "enable-logs":
            self.log_setup_busy = False
            self._update_log_setup_controls()
        if self.closing:
            return
        if generation != self._device_generation or target != self._device_key(self._device_config()):
            if kind == "enable-logs":
                name = (f"MuMu #{target[-1]}" if target[0] == "mumu" else
                        "macOS 客户端" if target[0] == "macos" else "Windows 客户端")
                self._log(f"{name} · {event['error'] or event['value']}", "error" if event["error"] else "success")
            return
        if not self.running:
            finish(event["value"], event["error"])

    def _detect_instances(self):
        from .backend import list_mumu_instances
        self.device_status_var.set("正在查找本机已启动的 MuMu 实例…")

        def detected(instances, error):
            if error or not instances:
                self.instance_combo.configure(values=())
                self.deck_combo.configure(values=())
                message = error or "未检测到运行中的 MuMu 实例，请启动模拟器后重新检测。"
                self.device_status_var.set(message)
                if self.mode_var.get() != "普通竞技场":
                    self.deck_info_var.set(message)
                self._log(message, "error")
                return
            labels = {instance.index: f"{instance.index} · {instance.name}" for instance in instances}
            self.instance_combo.configure(values=list(labels.values()))
            selected = self._device_config().mumu_index
            if selected not in labels and len(labels) == 1 and not self._instance_chosen:
                selected = next(iter(labels))
            if selected not in labels:
                self.deck_combo.configure(values=())
                message = f"MuMu #{selected} 当前未运行。请在设置中选择运行中的实例，或启动该实例后重新检测。"
                self.device_status_var.set(message)
                if self.mode_var.get() != "普通竞技场":
                    self.deck_info_var.set(message)
                self._log(message)
                return
            self.instance_var.set(labels[selected])
            self._select_instance()
            self.device_status_var.set(f"已检测到 {len(labels)} 个运行实例，当前使用 {labels[selected]}。")

        self._device_work("instances", list_mumu_instances, detected)

    def _refresh_decks(self, quiet=False):
        if self.mode_var.get() == "普通竞技场":
            return
        from .backend import deck_install

        def show(available, error):
            if self.mode_var.get() == "普通竞技场":
                return
            if error:
                self.deck_combo.configure(values=())
                self.deck_info_var.set(f"{self._device_label()} 读取卡组失败：{error}")
                if not quiet:
                    self._log(self.deck_info_var.get(), "error")
                return
            mode = MODE_LABELS[self.mode_var.get()]
            eligible = decks_for_mode(available, mode)
            names = [d["name"] for d in eligible]
            self.deck_combo.configure(values=names)
            if self.deck_var.get() not in names and any(d["name"] == self.deck_var.get() for d in available):
                self.deck_var.set("")
            if available:
                self.deck_info_var.set(f"{self._device_label()} · {self.mode_var.get()}可选 {len(eligible)} 套卡组。")
            else:
                self.deck_info_var.set(f"{self._device_label()} 尚无卡组日志。请在该设备打开套牌选择页后刷新，或填写卡组完整名称。")
            if not quiet: self._log(self.deck_info_var.get())

        config = self._device_config()
        if config.backend == "mumu":
            self.deck_info_var.set(f"正在读取 {self._device_label()} 的卡组日志…")
            self._device_work("decks", lambda c: decks(deck_install(c, sync=True)), show)
        else:
            try:
                show(decks(deck_install(config)), "")
            except Exception as exc:
                show(None, str(exc))

    def _open_strategy_library(self):
        from .backend import deck_install
        config = self._device_config()
        if config.backend == "mumu" and not self.running:
            def open_library(install, error):
                if error:
                    self._log(f"{self._device_label()} 读取策略所需日志失败：{error}", "error")
                    install = deck_install(config)
                self._show_strategy_library(install, cached=bool(error))

            self._device_work("strategy-library", lambda c: deck_install(c, sync=True), open_library)
        else:
            self._show_strategy_library(deck_install(config))

    def _show_strategy_library(self, install, *, cached=False):
        from .cards import Cards, decode_deck, printed_text
        from .core_strategy import assess_deck
        from .old_gods import ABILITIES
        from .config import DECK_FORMATS, latest_session
        from .logs import client_data_version
        from .strategy_library import (ARENA_PLANS, CLASS_NAMES, PATCH, STYLE_NAMES, current_card_rules,
                                       guides_for, ladder_applies, ladder_cards_apply, snapshot_applies, study_for)

        panel = tk.Toplevel(self)
        panel.title("职业策略库")
        panel.transient(self)
        body = ttk.Frame(panel, padding=16)
        body.pack(fill="both", expand=True)
        version = client_data_version(latest_session(install))
        status = "本机数据版本待核对"
        if ladder_applies(version, datetime.now().date()):
            status = "本机数据与资料日期匹配"
        elif version is not None:
            status = f"历史参考 · 数据 {version} 或日期超出适用范围"
        if cached:
            status = "模拟器日志同步失败，显示上次读取的数据 · " + status
        cards = Cards(auto_download=False)
        day = datetime.now().date()
        field = ladder_cards_apply(version, day)
        compatible = current_card_rules(cards) and (snapshot_applies(version, day) or field)
        hero = "PALADIN"
        selected_code = ""
        actual_format = ""
        actual_match = None
        actual_core = None
        missing_core = ""
        selected = []
        mode = MODE_LABELS[self.mode_var.get()]
        try:
            selected = [d for d in decks_for_mode(decks(install), mode) if d["name"] == self.deck_var.get()]
            if len(selected) == 1:
                selected_code = selected[0]["code"]
                deck = decode_deck(selected_code)
                heroes = deck["heroes"]
                hero = cards.by_dbf.get(heroes[0], {}).get("cardClass", hero) if heroes else hero
                fmt = next((key for key, value in DECK_FORMATS.items() if value == deck["format"]), "")
                actual, actual_match, actual_core, missing_core = assess_deck(
                    cards, selected_code, hero, version if compatible else None, fmt, field=field)
                if actual:
                    actual_format = fmt
        except (OSError, ValueError):
            pass
        classes = list(CLASS_NAMES)
        ttk.Label(body, text="职业").pack(anchor="w")
        profession = ttk.Combobox(body, state="readonly", values=[CLASS_NAMES[h] for h in classes])
        profession.current(classes.index(hero) if hero in classes else classes.index("PALADIN"))
        profession.pack(fill="x", pady=(3, 10))
        tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True)
        actual_hero = hero
        def constructed_tab(label, fmt):
            page = ttk.Frame(tabs, padding=12)
            tabs.add(page, text=label)
            ttk.Label(page, text=f"{PATCH}  ·  {status}").pack(anchor="w")
            selector = ttk.Combobox(page, state="readonly", width=49)
            selector.pack(fill="x", pady=8)
            description = tk.StringVar(page)
            ttk.Label(page, textvariable=description, justify="left", wraplength=460).pack(anchor="w")
            copied = tk.StringVar(page)
            guides = ()
            has_actual = False

            def selected_entry():
                index = selector.current()
                if has_actual and index == 0:
                    return actual_match.guide if actual_match else None, selected_code, selected[0]["name"], True
                guide = guides[index - int(has_actual)]
                return guide, guide.code, guide.name, False

            def card_names(counts):
                return "、".join(f"{cards.get(cid).get('name', cid)} ×{n}" for cid, n in counts)

            def show(*_):
                copied.set("")
                guide, _, _, actual = selected_entry()
                if actual:
                    if not actual_match:
                        if actual_core:
                            names = "、".join(cards.get(cid).get("name", cid) for cid in actual_core.core_cards)
                            message = f"{actual_core.name} · 核心打法\n支持此打法的核心牌　{names}\n起手按实际组件和费用曲线选择。"
                        else:
                            message = ("当前牌表采用实际费用曲线和场面决策。" if compatible
                                       else "当前版本或日期缺少已核对的构筑参考。")
                        description.set("\n".join(filter(None, (message, missing_core, "可在下方查看本套牌的主牌与备选。"))))
                        return
                    info = [guide.name + "  ·  " + STYLE_NAMES[guide.style]]
                    if guide.code:
                        info.append(f"主牌与参考相同 {actual_match.overlap}/{actual_match.total} 张")
                    if actual_match.core_cards:
                        info.append("支持此打法的核心牌　" + "、".join(cards.get(cid).get("name", cid)
                                                                for cid in actual_match.core_cards))
                    if actual_match.missing:
                        info.append("比参考少带　" + card_names(actual_match.missing))
                    if actual_match.added:
                        info.append("比参考多带　" + card_names(actual_match.added))
                    if actual_match.sideboard_changed:
                        info.append("备选配置有变化，开局效果按实际选择计算。")
                    if actual_match.exact:
                        info.extend(["", guide.plan])
                    else:
                        info.append("\n留牌和检索使用本套牌的可用组件，交换与斩杀按当前场面判断。")
                    description.set("\n".join(info))
                    return
                names = [cards.get(cid).get("name", cid) for cid in guide.openers.split()]
                origin = ("HSGuru 参考牌表" if guide.study else "本机卡表" if guide.reference == ""
                          else "vS #362" if fmt == "FT_STANDARD" else "狂野传说卡表 #396")
                lines = [f"{origin}  ·  {STYLE_NAMES[guide.style]}"]
                entry = study_for(guide, fmt)
                if entry:
                    lines.append(f"12 月 1 日三日传说 · {entry.archetype} 原型 {entry.winrate:.1f}%（{entry.games:,} 局）")
                    if entry.top_legend:
                        rate, games = entry.top_legend
                        lines.append(f"顶端传说 {rate:.1f}%（{games:,} 局）")
                lines.extend(["", f"起手优先留{'、'.join(names)}。", "", guide.plan])
                if entry and entry.matchups:
                    lines.append("\n对阵采样　" + "，".join(f"{name} {rate:.1f}%（{games:,} 局）"
                                                      for name, rate, games in entry.matchups))
                description.set("\n".join(lines))
            def copy_code():
                _, code, _, _ = selected_entry()
                self.clipboard_clear()
                self.clipboard_append(code)
                copied.set(f"已复制{label}卡组代码")
            def card_texts():
                from tkinter.scrolledtext import ScrolledText

                guide, code, title, actual = selected_entry()
                deck = decode_deck(code)
                detail = tk.Toplevel(panel)
                detail.title(title)
                detail.transient(panel)
                text = ScrolledText(detail, wrap="word", width=72, height=29, padx=12, pady=10)
                text.pack(fill="both", expand=True)
                if actual:
                    text.insert("end", "当前选中套牌的主牌与备选\n\n")
                elif guide.study:
                    text.insert("end", f"{guide.study.list_scope}　{guide.study.listed_at[:10]} UTC\n{guide.source}\n\n")
                rows = [(dbf, count, None) for dbf, count in deck["cards"]] + deck["sideboards"]
                for dbf, count, owner in sorted(rows, key=lambda row: (row[2] or 0, cards.by_dbf.get(row[0], {}).get("cost", 0), row[0])):
                    card = cards.by_dbf.get(dbf, {})
                    part = f"【{cards.by_dbf.get(owner, {}).get('name', owner)}备选】" if owner else ""
                    stats = f"　{card.get('attack', 0)}/{card.get('health', 0)}" if card.get("type") == "MINION" else ""
                    text.insert("end", f"{part}{count} × {card.get('name', dbf)}　{card.get('cost', '?')} 费{stats}\n")
                    if card.get("text"):
                        text.insert("end", printed_text(card) + "\n")
                    for ability in ABILITIES.get(card.get("id"), ()):
                        power = cards.get(ability)
                        text.insert("end", f"  {power.get('name', ability)}　{printed_text(power)}\n")
                    text.insert("end", "\n")
                text.configure(state="disabled")
            def refresh(hero):
                nonlocal guides, has_actual
                guides = guides_for(fmt, hero, field=True)
                has_actual = actual_hero == hero and actual_format == fmt
                entries = [f"当前套牌 · {selected[0]['name']}"] if has_actual else []
                selector.configure(values=entries + [g.name for g in guides])
                default = next((i for i, g in enumerate(guides) if g.key in ("pure-paladin", "cta-paladin")), 0)
                selector.current(0 if has_actual else default)
                show()
            selector.bind("<<ComboboxSelected>>", show)
            buttons = ttk.Frame(page)
            buttons.pack(anchor="w", pady=(12, 3))
            ttk.Button(buttons, text="卡牌效果与备选牌", command=card_texts).pack(side="left")
            ttk.Button(buttons, text="复制卡组代码", command=copy_code).pack(side="left", padx=6)
            ttk.Label(page, textvariable=copied).pack(anchor="w")
            return refresh
        standard = constructed_tab("标准", "FT_STANDARD")
        wild = constructed_tab("狂野", "FT_WILD")
        arena = ttk.Frame(tabs, padding=12)
        tabs.add(arena, text="竞技场选牌")
        draft = tk.StringVar(arena)
        ttk.Label(arena, textvariable=draft, justify="left", wraplength=460).pack(anchor="w")
        def refresh(*_):
            hero = classes[profession.current()]
            standard(hero)
            wild(hero)
            plan = ARENA_PLANS[hero]
            advice = (f"{CLASS_NAMES[hero]} · 普通竞技场\n\n30 张牌的初始参考为低费站场 {plan.early}、解牌 {plan.removal}、"
                      f"补牌 {plan.refill}、高费 {plan.expensive}。\n\n每次根据实际三选一或整组供选，结合已选牌比较。"
                      "至少确认 12 张后，按当轮曲线和解牌数量调整攻守。")
            if hero == "PALADIN":
                advice += "\n\n圣骑士先补二费站场。警戒哨卫和血色斗士按已选中立牌估价，时间流具象按已选光环估价。"
            draft.set(advice)
        profession.bind("<<ComboboxSelected>>", refresh)
        refresh()
        preferred = 2 if mode == "arena" else 1 if mode == "wild" or mode == "casual" and selected and selected[0]["format"] == 1 else 0
        tabs.select(preferred)

    def _enable_logs(self):
        from .backend import enable_backend_logs
        if self.log_setup_busy or self.running:
            return
        self.log_setup_busy = True
        self._update_log_setup_controls()
        name = self._device_label()
        self._log(f"正在为 {name} 启用游戏日志…")

        def done(message, error):
            if error:
                self._log(f"{name} 日志配置失败：{error}", "error")
                messagebox.showerror("日志配置失败", f"{name}\n{error}", parent=self)
            else:
                self._log(f"{name} · {message}", "success")
                messagebox.showinfo("游戏日志", f"{name}\n{message}", parent=self)

        self._device_work("enable-logs", enable_backend_logs, done)

    def _update_log_setup_controls(self):
        busy = self.running or self.log_setup_busy
        self.log_button.configure(state="disabled" if busy else "normal")
        self.start_button.configure(state="disabled" if busy or self.license_busy else "normal")
        self.observe_button.configure(state="disabled" if busy else "normal")

    def _mac_activated(self, event):
        if event.widget is self and not self.closing and not self.running:
            self._refresh_mac_permissions()

    def _refresh_mac_permissions(self, *, observe=False):
        from .mac_driver import MAC_PERMISSIONS, mac_permission_issue, mac_permissions
        try:
            permissions = mac_permissions()
        except RuntimeError as error:
            self.mac_permission_label.configure(text="无法检查系统权限", fg=RED)
            return str(error)
        for index, (key, allowed) in enumerate(permissions.items(), start=1):
            label = MAC_PERMISSIONS[key][0]
            self.mac_permission_buttons[key].configure(
                text=f"{label} · 已允许" if allowed else f"开启{label}  ⌘{index}",
                state="disabled" if allowed or self.running else "normal")
        ready = all(permissions.values())
        if ready:
            hint = "权限已就绪"
        elif permissions["screen_capture"]:
            hint = "可只读观察，自动操作还需要权限"
        else:
            hint = "读取游戏画面需要屏幕录制"
        self.mac_permission_label.configure(text=hint, fg=GREEN if ready else GOLD)
        issue = mac_permission_issue({"screen_capture": permissions["screen_capture"]} if observe else permissions)
        if not issue and self.phase_var.get() == "等待系统权限" and ready:
            self.phase_var.set("等待开始")
            self.message_var.set("系统权限已就绪，可以开始对战。")
            self._log("系统权限已就绪。", "success")
        return issue

    def _request_mac_permission(self, key):
        if self.running:
            return
        from .mac_driver import MAC_PERMISSIONS, request_mac_permission
        label = MAC_PERMISSIONS[key][0]
        self._log(f"正在检查{label}。若系统要求重新打开应用，请按提示重启控制台。")
        try:
            request_mac_permission(key)
        except RuntimeError as error:
            messagebox.showerror("系统权限", str(error), parent=self)
        self._refresh_mac_permissions()

    def _set_running(self, running):
        self.running = running
        if running:
            self._device_generation += 1
        self._focus_changed()
        self.stop_button.configure(state="normal" if running or self.managed else "disabled")
        for widget, normal in self.controls:
            widget.configure(state="disabled" if running else normal)
        self._update_log_setup_controls()
        self._update_badge()
        self._mode_changed()
        if sys.platform == "darwin" and not self._smoke:
            self._refresh_mac_permissions()

    def _start(self, observe=False, scheduled=False, *, click_test=False):
        if self.running or self.license_busy or self.log_setup_busy:
            return
        if click_test and self.managed:
            self.message_var.set("请先停止定时托管再测试点击。")
            return
        if not click_test and not self._save(quiet=True):
            if scheduled: self._disarm()
            return
        if not click_test and not observe and self.config_data.mode == "arena" and self.config_data.arena_ticket_goal:
            try:
                progress = self._ticket_progress()
            except (OSError, ValueError) as exc:
                self.phase_var.set("需要处理")
                self.message_var.set("无法核对通票任务：" + str(exc))
                self._log(self.message_var.get(), "error")
                if scheduled: self._disarm()
                return
            if progress and progress.get("completed"):
                self.phase_var.set("已完成")
                self.message_var.set("当前通票任务已完成。需要再次用票时，请点击“新建通票任务”。")
                self.arena_progress_var.set(ticket_progress_text(progress))
                self._log(self.message_var.get())
                if scheduled: self._disarm()
                return
        if not observe:
            status = self.license_manager.status()
            # Engine.run refreshes signed leases before accessing the game window.
            if not status["valid"] and status.get("code") != "LEASE_EXPIRED":
                self._show_license(status)
                self.tabs.select(self.authorization_tab)
                self.message_var.set(status["message"])
                self._log("未启动自动对战：" + status["message"], "error")
                if scheduled: self._disarm()
                return
        if click_test or self.config_data.backend == "macos":
            issue = self._refresh_mac_permissions(observe=observe)
            if issue:
                self.tabs.select(0)
                self.phase_var.set("等待系统权限")
                self.message_var.set(issue)
                self._log("未启动：" + issue, "error")
                if scheduled: self._disarm()
                return
        try:
            from .engine import Engine
            # The desktop controller owns scheduling. A manual Start always starts now,
            # and a scheduled run is launched only after the local window is active.
            config = self._device_config() if click_test else self.config_data
            self.engine = Engine(replace(config, schedule_enabled=False), emit=self.events.put)
        except Exception as exc:
            self._log(f"启动失败：{exc}", "error")
            messagebox.showerror("启动失败", str(exc), parent=self)
            if scheduled: self._disarm()
            return
        self.observe = observe
        self.started_at = time.monotonic()
        self.last_snapshot = {}
        self._show_games(0)
        self.stats_vars["wins"].set("—")
        self.stats_vars["actions"].set("0")
        self.phase_var.set("只读观察启动中" if observe else "准备运行")
        name = self._device_label()
        self.message_var.set("正在检查炉石画面，只测试一次大厅点击。F8 停止。" if click_test else
                             f"正在连接 {name}，请在该实例中打开炉石。" if self.config_data.backend == "mumu" else
                             "正在初始化只读观察，请保持炉石在前台。" if observe else
                             "正在初始化引擎，自动恢复炉石前台已开启，F8 停止。" if self.config_data.auto_focus else
                             "正在初始化引擎，请保持炉石在前台。")
        self._set_running(True)
        if click_test:
            self._log("仅点击一次启动页入口、已识别的启动通知或主菜单的竞技模式入口，不匹配、不使用通票。")
        elif self.config_data.mode == "arena":
            if observe:
                self._log(f"{name} · 开始只读观察 · 普通竞技场")
            elif self.config_data.arena_ticket_goal:
                self._log(f"{name} · 继续普通竞技场通票任务 · 目标 {self.config_data.arena_ticket_goal} 张 · 自动选职业和卡牌 · 完成最后一轮后停止")
            else:
                self._log(f"{name} · 开始普通竞技场 · 自动选职业和卡牌 · 目标 {self.config_data.max_games} 局 · "
                          f"通票上限 {self.config_data.arena_entries} 张")
        else:
            mode = "只读观察" if observe else self.mode_var.get()
            self._log(f"{name} · 开始{mode} · {self.config_data.deck_name} · {self.config_data.max_games} 局")
        if scheduled:
            self.schedule_started = self.schedule_window
        self.worker = threading.Thread(target=self._run_worker, args=(self.engine, observe, click_test), daemon=True,
                                       name="lushi-engine")
        self.worker.start()
        if config.backend in ("windows", "macos"):
            self.iconify()

    def _run_worker(self, engine, observe, click_test=False):
        try:
            if click_test:
                engine.run(click_test=True)
            else:
                engine.run(observe=observe)
        except Exception as exc:
            self.events.put({"event": "error", "message": str(exc)})
            DATA.mkdir(parents=True, exist_ok=True)
            try:
                with (DATA / "ui-errors.log").open("a", encoding="utf-8") as stream:
                    stream.write(f"\n{datetime.now().isoformat()}\n{traceback.format_exc()}")
            except OSError:
                pass
        finally:
            self.events.put({"event": "_worker_done"})

    def _stop(self):
        self._disarm()
        if self.engine and self.running:
            self.engine.stop()
            self.phase_var.set("正在停止")
            self.message_var.set("正在结束当前动作。")
            self._log("已请求停止。")
            self.stop_button.configure(state="disabled")

    def _toggle_managed(self):
        if self.managed:
            self._stop()
            return
        if self.running:
            self._log("请先结束当前运行，再启用托管。")
            return
        self.schedule_enabled_var.set(True)
        if not self._save(quiet=True):
            return
        self.managed = True
        self.schedule_started = None
        self.manage_button.configure(text="取消托管")
        self.stop_button.configure(state="normal")
        self.schedule_var.set("已托管 · 等待时段")
        target = (f"续跑 {self.config_data.arena_ticket_goal} 张通票任务，时段结束暂停，进度保留"
                  if self.config_data.mode == "arena" and self.config_data.arena_ticket_goal
                  else f"每时段 {self.config_data.max_games} 局")
        self._log(f"已启用托管：{self.config_data.schedule_start}–{self.config_data.schedule_end}，{target}。")
        self._check_schedule()

    def _disarm(self):
        self.managed = False
        self.schedule_var.set("托管未启用")
        self.manage_button.configure(text="启用托管")
        if not self.running: self.stop_button.configure(state="disabled")

    def _check_schedule(self):
        if not self.managed or self.closing:
            return
        c = self.config_data
        now = datetime.now()
        current = now.strftime("%H:%M")
        active = in_schedule(c.schedule_start, c.schedule_end, now)
        date = now.date()
        if c.schedule_start > c.schedule_end and current < c.schedule_end:
            date -= timedelta(days=1)
        self.schedule_window = f"{date}:{c.schedule_start}-{c.schedule_end}"
        if not active:
            self.schedule_var.set("已托管 · 等待时段")
            if self.running:
                self.engine.stop()
                self._log("运行时段结束，已请求停止。")
            return
        if self.running:
            self.schedule_var.set("已托管 · 时段运行中")
        elif self.schedule_started != self.schedule_window:
            self._start(scheduled=True)
        else:
            self.schedule_var.set("时段任务完成 · 等待下次")

    def _snapshot(self, data):
        self.last_snapshot.update(data)
        phase = data.get("phase")
        if phase:
            self.phase_var.set(PHASE_LABELS.get(str(phase), str(phase)))
        if data.get("message"):
            self.message_var.set(str(data["message"]))
        games = self.last_snapshot.get("games", 0)
        wins = self.last_snapshot.get("wins", 0)
        losses = self.last_snapshot.get("losses", 0)
        self._show_games(games)
        progress = self.last_snapshot.get("arena_tickets")
        if isinstance(progress, dict) and progress.get("task_id") == getattr(self.config_data, "arena_task_id", ""):
            self.arena_progress_var.set(ticket_progress_text(progress))
        if isinstance(games, (int, float)) and games:
            self.stats_vars["wins"].set(f"{wins / games:.0%}  ·  {wins}胜 {losses}负")
        self.stats_vars["actions"].set(str(self.last_snapshot.get("actions", 0)))
        if "elapsed" in data:
            try: self._elapsed(float(data["elapsed"]))
            except (TypeError, ValueError): pass
        if "turn" in data:
            self.board_var.set(f"第 {data['turn']} 回合  ·  {self.phase_var.get()}")
        if "hand" in data:
            hand = data["hand"]
            if isinstance(hand, list):
                hand = "  /  ".join(str(e.get("name") or e.get("card_id") or e) if isinstance(e, dict) else str(e) for e in hand)
            self.hand_var.set(str(hand) or "当前没有手牌")
        details = data.get("board") or data.get("details")
        if details is not None:
            content = details if isinstance(details, str) else json.dumps(details, ensure_ascii=False, indent=2, default=str)
            self.details_text.configure(state="normal")
            self.details_text.delete("1.0", "end")
            self.details_text.insert("end", content)
            self.details_text.configure(state="disabled")

    def _drain(self):
        if self.closing and not self.running and not self.log_setup_busy:
            self.destroy()
            return
        try:
            for _ in range(200):
                event = self.events.get_nowait()
                if not isinstance(event, dict):
                    self._log(str(event)); continue
                kind = event.get("event", event.get("type", "log"))
                if kind == "_device_done":
                    self._finish_device_work(event)
                    continue
                if kind == "_license_done":
                    self._finish_license_action(event)
                    continue
                if kind == "_worker_done":
                    self._set_running(False)
                    self._show_license(self.license_manager.status())
                    if self.phase_var.get() not in ("需要处理", "任务完成", "已完成"):
                        self.phase_var.set("已停止")
                    self.message_var.set(str(self.last_snapshot.get("message", "本次运行已结束，可查看执行记录。")))
                    if not self.managed and not self.closing:
                        self.deiconify()
                    continue
                if kind in ("snapshot", "status", "stats", "board", "finished", "error"):
                    data = event.get("snapshot", event.get("data", event))
                    if isinstance(data, dict): self._snapshot(data)
                if kind in ("log", "error", "finished") or (
                        kind == "status" and event.get("phase") in ("进入竞技场", "暂停输入")):
                    message = event.get("message") or event.get("text")
                    if not message:
                        message = "运行结束 · " + str(event.get("phase", "已停止")) if kind == "finished" else str(event)
                    self._log(str(message), "error" if kind == "error" else "")
                if kind == "error":
                    self.phase_var.set("需要处理")
                if kind == "finished" and not event.get("phase"):
                    self.phase_var.set("已停止")
        except queue.Empty:
            pass
        self.after(150, self._drain)

    def _elapsed(self, seconds):
        seconds = max(0, int(seconds))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        self.stats_vars["elapsed"].set(f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}")

    def _tick(self):
        if self.running:
            self._elapsed(time.monotonic() - self.started_at)
            try:
                snap = self.engine.snapshot()
                if isinstance(snap, dict): self._snapshot(snap)
            except Exception:
                # A worker may be completing while the last snapshot is queried.
                pass
        self._check_schedule()
        self.after(1000, self._tick)

    def _log(self, message, tag=""):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{datetime.now():%H:%M:%S}  {message}\n", tag)
        self.log_lines += str(message).count("\n") + 1
        if self.log_lines > 1500:
            self.log_text.delete("1.0", "501.0")
            self.log_lines -= 500
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _open_records(self):
        DATA.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.Popen(["/usr/bin/open", str(DATA)])
        else:
            os.startfile(str(DATA))

    def _close(self):
        self.closing = True
        self._disarm()
        if self.running and self.engine:
            self.engine.stop()
            self.phase_var.set("正在停止后关闭")
            self.message_var.set("等待当前动作完成后关闭。")
            self.stop_button.configure(state="disabled")
        elif self.log_setup_busy:
            self.message_var.set("正在写入游戏日志配置，完成后自动关闭。")
        else:
            self.destroy()


def main():
    app = App()
    app.mainloop()

