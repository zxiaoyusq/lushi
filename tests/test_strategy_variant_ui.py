import tkinter as tk
from datetime import datetime
from tkinter import ttk

import pytest

from lushi import ui
from lushi.cards import Cards
from lushi.strategy_library import CTA_PALADIN, DATA_VERSION
from test_deck_variant_matching import edit_deck


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


def test_library_opens_and_copies_the_selected_variant(monkeypatch):
    class ReviewedDay(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 1, 12)

    try:
        root = tk.Tk()
    except tk.TclError as err:
        pytest.skip(str(err))
    root.withdraw()
    try:
        cards = Cards(auto_download=False)
        code = edit_deck(cards, CTA_PALADIN.code, [("LOOT_093", "CS2_088")])
        root.path_var = tk.StringVar(root, "")
        root._device_config = lambda: ui.Config()
        root._show_strategy_library = lambda install: ui.App._show_strategy_library(root, install)
        root.mode_var = tk.StringVar(root, "狂野天梯")
        root.deck_var = tk.StringVar(root, "换过一张的骑士")
        monkeypatch.setattr(ui, "decks", lambda _: [{"name": root.deck_var.get(), "format": 1, "code": code}])
        monkeypatch.setattr(ui, "datetime", ReviewedDay)
        monkeypatch.setattr("lushi.config.latest_session", lambda _: None)
        monkeypatch.setattr("lushi.logs.client_data_version", lambda _: DATA_VERSION)
        copied = []
        monkeypatch.setattr(root, "clipboard_clear", copied.clear)
        monkeypatch.setattr(root, "clipboard_append", copied.append)
        ui.App._open_strategy_library(root)
        panel = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        book = next(w for w in descendants(panel) if isinstance(w, ttk.Notebook))
        page = book.nametowidget(book.select())
        selector = next(w for w in descendants(page) if isinstance(w, ttk.Combobox))
        assert selector.get() == "当前套牌 · 换过一张的骑士"
        labels = [w.cget("textvariable") for w in descendants(page) if isinstance(w, ttk.Label)]
        details = "\n".join(root.getvar(var) for var in labels if var)
        assert "29/30" in details and "核心牌" in details and "比参考少带　战斗号角 ×1" in details
        buttons = {w.cget("text"): w for w in descendants(page) if isinstance(w, ttk.Button)}
        buttons["复制卡组代码"].invoke()
        assert copied == [code]
        buttons["卡牌效果与备选牌"].invoke()
        card_list = next(w for w in descendants(panel) if isinstance(w, tk.Text))
        assert "1 × 战斗号角" in card_list.get("1.0", "end")
        selector.current(1)
        buttons["复制卡组代码"].invoke()
        assert copied != [code]
    finally:
        root.destroy()
