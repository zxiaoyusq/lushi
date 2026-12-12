"""Task budget controls without creating a Tk window or sending game inputs."""
from types import SimpleNamespace

import pytest
from dataclasses import replace

from lushi.ui import App, ticket_progress_text, ticket_task_settings
from lushi.config import Config


def config(task_id="", target=0):
    return SimpleNamespace(arena_task_id=task_id, arena_ticket_goal=target)


def test_first_goal_gets_identity_and_restart_keeps_identity():
    first = ticket_task_settings(config(), enabled=True, count=10)
    assert first["arena_task_id"]
    resumed = ticket_task_settings(SimpleNamespace(**first), enabled=True, count=10,
                                   progress={"target": 10, "confirmed": 3, "pending": None, "completed": False})
    assert resumed == first


def test_completed_task_is_not_implicitly_replaced_on_start():
    result = ticket_task_settings(config("existing", 10), enabled=True, count=10,
                                  progress={"target": 10, "confirmed": 10, "completed": True})
    assert result["arena_task_id"] == "existing"


def test_target_change_cannot_reset_existing_budget():
    with pytest.raises(ValueError, match="新建"):
        ticket_task_settings(config("existing", 10), enabled=True, count=5)


def test_switching_mode_retains_identity_for_later_resume():
    inactive = ticket_task_settings(config("existing", 10), enabled=False, count=10)
    assert inactive == {"arena_task_id": "existing", "arena_ticket_goal": 0}
    resumed = ticket_task_settings(SimpleNamespace(**inactive), enabled=True, count=10,
                                   progress={"target": 10})
    assert resumed == {"arena_task_id": "existing", "arena_ticket_goal": 10}


def test_pending_goal_cannot_be_disabled_to_get_fresh_session_budget():
    with pytest.raises(ValueError, match="不能切换"):
        ticket_task_settings(config("pending", 10), enabled=False, count=10,
                             progress={"target": 10, "pending": True})


def test_nonpending_goal_can_be_disabled_without_losing_identity():
    result = ticket_task_settings(config("existing", 10), enabled=False, count=10,
                                  progress={"target": 10, "pending": False, "confirmed": 2})
    assert result == {"arena_task_id": "existing", "arena_ticket_goal": 0}


def test_saved_ledger_target_prevents_changing_goal_after_switching_mode():
    with pytest.raises(ValueError, match="新建"):
        ticket_task_settings(config("existing", 0), enabled=True, count=5, progress={"target": 10})


def test_explicit_new_task_creates_new_identity():
    result = ticket_task_settings(config("completed", 10), enabled=True, count=2,
                                  progress={"target": 10, "completed": True}, new_task=True)
    assert result["arena_task_id"] != "completed"
    assert result["arena_ticket_goal"] == 2


def test_pending_entry_blocks_new_budget_even_on_explicit_new_task():
    with pytest.raises(ValueError, match="待确认"):
        ticket_task_settings(config("pending", 10), enabled=True, count=10,
                             progress={"target": 10, "pending": {"attempt": True}}, new_task=True)


@pytest.mark.parametrize("count", [0, -1, 11, True, 1.0])
def test_ticket_goals_require_bounded_integer(count):
    with pytest.raises(ValueError):
        ticket_task_settings(config(), enabled=True, count=count)


def test_progress_keeps_pending_distinct_from_confirmed_usage():
    text = ticket_progress_text({"confirmed": 2, "target": 10, "pending": {"attempt": True}})
    assert "2 / 10" in text
    assert "待确认" in text
    assert "已完成全部轮次" not in text


def test_full_ticket_count_does_not_claim_rounds_complete():
    text = ticket_progress_text({"confirmed": 10, "target": 10, "completed": False})
    assert "10 / 10" in text
    assert "已完成全部轮次" not in text


class Var:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


@pytest.mark.parametrize("mode", ["普通竞技场", "标准天梯"])
def test_read_config_checks_pending_ledger_even_when_goal_checkbox_is_off(mode):
    app = SimpleNamespace(
        config_data=Config(mode="arena", arena_ticket_goal=10, arena_task_id="pending"),
        path_var=Var("unused"), deck_var=Var("快攻瞎"),
        strategy_var=Var("均衡 · 场面优先"), games_var=Var("10"),
        minutes_var=Var("60"), delay_var=Var("1.3"),
        auto_focus_var=Var(False),
        schedule_enabled_var=Var(False), schedule_start_var=Var("20:00"), schedule_end_var=Var("23:00"),
        mode_var=Var(mode), arena_entries_var=Var("10"), arena_goal_var=Var(False),
        _ticket_progress=lambda: {"target": 10, "pending": True},
        _new_ticket_task_requested=False,
    )
    app._device_config = lambda: replace(app.config_data, install_dir=app.path_var.get())
    with pytest.raises(ValueError, match="不能切换"):
        App._read_config(app)


def test_completed_task_start_does_not_initialize_engine_or_renew_budget():
    progress = {"task_id": "done", "target": 10, "confirmed": 10, "completed": True}
    messages = []
    app = SimpleNamespace(
        running=False, license_busy=False, log_setup_busy=False,
        _save=lambda **kwargs: True,
        config_data=SimpleNamespace(mode="arena", arena_ticket_goal=10, arena_task_id="done"),
        _ticket_progress=lambda: progress,
        phase_var=Var(), message_var=Var(), arena_progress_var=Var(),
        _log=lambda message, *args: messages.append(message),
    )
    App._start(app)
    assert app.phase_var.get() == "已完成"
    assert "新建通票任务" in app.message_var.get()
    assert not hasattr(app, "engine")
    assert app.config_data.arena_task_id == "done"


def test_corrupt_ledger_prevents_start_before_engine_input():
    def broken_progress():
        raise ValueError("损坏")
    app = SimpleNamespace(
        running=False, license_busy=False, log_setup_busy=False,
        _save=lambda **kwargs: True,
        config_data=SimpleNamespace(mode="arena", arena_ticket_goal=10, arena_task_id="task"),
        _ticket_progress=broken_progress,
        phase_var=Var(), message_var=Var(), _log=lambda *args: None,
    )
    App._start(app)
    assert app.phase_var.get() == "需要处理"
    assert not hasattr(app, "engine")


@pytest.mark.parametrize("enabled", [False, True])
def test_ui_reads_auto_focus_without_changing_ticket_identity(tmp_path, enabled):
    (tmp_path / "Hearthstone.exe").touch()
    app = SimpleNamespace(
        config_data=Config(backend="windows", mode="arena", arena_ticket_goal=10, arena_task_id="ongoing"),
        path_var=Var(str(tmp_path)), deck_var=Var("快攻瞎"),
        strategy_var=Var("均衡 · 场面优先"), games_var=Var("10"),
        minutes_var=Var("60"), delay_var=Var("1.3"), auto_focus_var=Var(enabled),
        schedule_enabled_var=Var(False), schedule_start_var=Var("20:00"), schedule_end_var=Var("23:00"),
        mode_var=Var("普通竞技场"), arena_entries_var=Var("10"), arena_goal_var=Var(True),
        _ticket_progress=lambda: {"target": 10, "pending": False, "confirmed": 3},
        _new_ticket_task_requested=False,
    )
    app._device_config = lambda: replace(app.config_data, install_dir=app.path_var.get())
    result = App._read_config(app)
    assert result.auto_focus is enabled
    assert result.arena_task_id == "ongoing" and result.arena_ticket_goal == 10


def test_focus_notice_distinguishes_restore_from_pause():
    app = SimpleNamespace(auto_focus_var=Var(False), backend_var=Var("Windows 客户端"))
    assert "暂停" in App._focus_message(app)
    app.auto_focus_var.set(True)
    text = App._focus_message(app)
    assert "自动切回" in text and "F8" in text and "只读观察不切换" in text
