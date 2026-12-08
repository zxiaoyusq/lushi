"""Offline Arena scenarios with the real MuMu input adapter and an in-memory guest."""
import json
from pathlib import Path

import pytest
from PIL import Image

from lushi.arena import ArenaController, CardNameResolver
from lushi.cards import Cards
from lushi.config import Config
from lushi.draft import DraftAdvisor
from lushi.engine import Engine
from lushi.mumu_logs import MuMuLogs
from lushi.vision import Scene, Vision
from test_arena import CARD_DATA, box, draft_scene, mana_gem_frame
from test_mumu import driver, surface
from test_mumu_logs import Guest


@pytest.fixture
def arena(tmp_path, monkeypatch):
    monkeypatch.setattr("lushi.arena.DATA", tmp_path)
    monkeypatch.setattr("lushi.engine.DATA", tmp_path)
    config = Config(backend="mumu", mumu_index=2, mode="arena", arena_entries=0, install_dir=str(tmp_path / "pc"))
    engine = Engine(config)
    engine.cards = Cards(data=CARD_DATA)
    engine.driver, device = driver()
    engine.pause = lambda duration: None
    guest = Guest(config.mumu_index)
    engine.mumu_logs = MuMuLogs(guest, data_root=tmp_path)
    engine.log_install_dir = str(engine.mumu_logs.install_dir)
    engine.mumu_logs.sync()
    controller = ArenaController(engine)
    try:
        yield controller, device, guest
    finally:
        controller.close()


def taps(device):
    return [event[-2:] for event in device.inputs if event[:5] == ("input", "touchscreen", "-d", "0", "tap")]


def test_single_pick_uses_strategy_and_counts_once_after_draft_advances(arena):
    controller, device, _ = arena
    old_deck = ["support"] * 5
    controller.data.update(hero_class="PALADIN", deck=list(old_deck))
    screen = draft_scene()
    assert controller.tick(screen, None)
    assert controller.data["pending"]["cards"] == ["spell"]
    assert taps(device) == [device.surface.pixel((.42, .4))]
    assert controller.data["deck"] == old_deck
    controller.tick(screen, None)
    assert controller.data["deck"] == old_deck
    screen.boxes[-1].text = "6/30"
    controller.tick(screen, None)
    assert controller.data["pending"] is None and controller.data["deck"] == old_deck + ["spell"]
    assert len(taps(device)) == 1 and controller.entries == 0


def test_package_row_uses_cancelled_touch_preview_and_receipts_from_selected_guest(arena, tmp_path):
    controller, device, guest = arena
    e = controller.engine
    e.cards = Cards(auto_download=False)
    controller.resolver = CardNameResolver(e.cards)
    controller.advisor = DraftAdvisor(e.cards)
    controller.data["hero_class"] = "PALADIN"
    fixture = Path(__file__).parent / "fixtures"
    before = Image.open(fixture / "package-monkey-before-20261116.png").convert("RGB")
    after = Image.open(fixture / "package-monkey-hover-20261116.png").convert("RGB")
    width, height = after.size
    device.surface = surface(frame=f"[0,0][{width},{height}]", size=f"{width}x{height}")
    e.vision = Vision()
    before_scene = e.vision.read(before)
    row = next(b for b in before_scene.boxes if .45 < b.x < .60 and .38 < b.y < .42)
    captured = []

    def capture_held():
        assert device.inputs[-1] == ("DOWN", device.surface.pixel((row.x, row.y)))
        captured.append(True)
        return after

    device.screenshot = capture_held
    overview = Scene([box("构建你的套牌", .45, .08), box("传说团队", .45, .16)])
    known_rows = Scene([box("包含卡牌", .5, .24), box("伞降咒符", .48, .303), box("惊险悬崖", .48, .349)])
    names = ["VAC_933", "TIME_020", "CORE_EX1_383"]
    anchors = [(.282, .32), (.416, .32), (.552, .32)]
    views = iter([("VAC_933", before_scene, before), (None, overview, None),
                  ("TIME_020", known_rows, mana_gem_frame(2)), (None, overview, None),
                  ("CORE_EX1_383", known_rows, mana_gem_frame(2)), (None, overview, None)])
    desktop = Path(e.config.install_dir) / "Logs" / guest.session
    desktop.mkdir(parents=True)
    (desktop / "Arena.log").write_text("Client chooses: other (EX1_383)\n", encoding="utf-8")
    other = Guest(8)
    other.put("Arena.log", b"Client chooses: another (EX1_383)\n")
    MuMuLogs(other, data_root=tmp_path).sync()
    receipt = bytearray()

    def read_scene(save=False):
        main, scene, frame = next(views)
        if main:
            assert taps(device)[-1] == device.surface.pixel(anchors[names.index(main)])
            receipt.extend(f"D 08:00:00 DraftManager - Client chooses: preview ({main})\n".encode())
            guest.put("Arena.log", bytes(receipt))
            e.last_frame = frame
        return scene

    e.read_scene = read_scene
    assert controller.tick(overview, None)
    offers = [[n, "VAC_925", "VAC_929"] for n in names]
    offers[0].append("VAC_938")  # This package row can only be resolved from the held card detail.
    selected = controller.advisor.rank(offers, [], "PALADIN")[0].index
    assert controller.preview_choices() == names
    assert json.loads(controller.data["pending"]["fingerprint"]) == offers
    assert controller.data["pending"]["cards"] == offers[selected]
    assert captured == [True]
    assert [event for event in device.inputs if event[0] in ("DOWN", "CANCEL")] == [
        (phase, device.surface.pixel((row.x, row.y))) for phase in ("DOWN", "CANCEL")]
    assert taps(device) == [device.surface.pixel(p) for anchor in anchors for p in (anchor, (.645, .54))] + [
        device.surface.pixel(anchors[selected])]
    assert controller.entries == 0


@pytest.mark.parametrize("played", [0, 1])
def test_ready_screen_reuses_existing_round_with_zero_entry_budget(arena, played):
    controller, device, _ = arena
    # Text and centers from the 1920×1092 MuMu ready screen on Dec 2.
    ready = Scene([box("竞技模式", .398, .026), box("最佳奖励", .406, .326), box("16张通票", .770, .464),
                   box("当前游戏", .397, .688), box("开始", .776, .765), box("圣骑士", .272, .809),
                   box("查看套牌", .520, .874)])
    assert ready.kind == "arena_ready" and controller.ticket_balance(ready) == 16
    assert ready.find("圣骑士", exact=True) == (.272, .809)
    controller.data.update(hero_class="PALADIN", deck=["support"] * 30)
    controller.engine.stats["games"] = played
    assert controller.tick(ready, None)
    assert controller.entries == 0 and not controller.entry_pending
    assert controller.data["hero_class"] == "PALADIN" and len(controller.data["deck"]) == 30
    assert controller.engine.awaiting_match is (played == 0)
    assert controller.engine.stop_event.is_set() is (played == 1)
    assert taps(device) == ([] if played else [device.surface.pixel((.776, .765))])
