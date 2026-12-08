"""Ticket spending is confirmed by game receipts and survives runner failures."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from lushi.arena_task import ArenaTicketTask, read_task_progress, task_path


OLD = "9570986318"


@pytest.fixture
def task_env(tmp_path):
    install = tmp_path / "game"
    log = install / "Logs" / "Hearthstone_2026_11_16_00_06_50" / "Arena.log"
    log.parent.mkdir(parents=True)
    log.write_text(f"D 00:00:00 DraftManager.OnChoicesAndContents - Draft Deck ID: {OLD}, Hero Card = HERO_06aq\n"
                   "D 00:00:01 SetDraftMode - NO_ACTIVE_DRAFT\n", encoding="utf-8")
    data = tmp_path / "data"
    opened = []

    def create(target=10, task_id="test-task"):
        task = ArenaTicketTask(str(install), task_id, target, data_root=data)
        opened.append(task)
        return task

    def append(*lines):
        with log.open("a", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")

    yield create, append, log, data, install
    for task in opened:
        task.close()


def begin(draft_id):
    return f"D 00:01:00 DraftManager.OnBegin - Got new draft deck with ID: {draft_id}"


def test_existing_active_draft_and_older_begins_are_not_ticket_spending(task_env):
    create, append, _, _, _ = task_env
    append(begin(OLD), "D 00:00:02 SetDraftMode - ACTIVE_DRAFT_DECK")
    task = create()
    task.reconcile()
    assert task.progress() == dict(task_id="test-task", target=10, confirmed=0, pending=False, completed=False)
    with pytest.raises(RuntimeError, match="进行中的"):
        task.reserve(28, "使用通票")


def test_reserved_click_is_durable_and_cannot_be_retried_after_restart(task_env):
    create, _, _, data, _ = task_env
    task = create()
    task.reserve(28, "使用通票")
    assert read_task_progress("test-task", data)["pending"] is True
    assert read_task_progress("test-task", data)["confirmed"] == 0
    task.close()
    restarted = create()
    with pytest.raises(RuntimeError, match="尚未确认"):
        restarted.reserve(28, "使用通票")
    assert restarted.progress()["confirmed"] == 0


def test_one_new_begin_confirms_once_even_after_log_duplicate_and_restart(task_env):
    create, append, _, data, _ = task_env
    task = create()
    task.reserve(28, "使用通票")
    append(begin("10001"), "D 00:01:00 SetDraftMode - DRAFTING")
    task.reconcile()
    task.close()
    append(begin("10001"))
    restarted = create()
    restarted.reconcile()
    assert read_task_progress("test-task", data)["confirmed"] == 1
    assert restarted.progress()["pending"] is False
    assert restarted.data["entries"][0]["tickets_before"] == 28
    assert restarted.data["entries"][0]["payment"] == "existing_ticket"


def test_active_deck_observation_without_begin_is_not_a_spending_receipt(task_env):
    create, append, _, _, _ = task_env
    task = create()
    task.reserve(28, "使用通票")
    append("D 00:01:00 DraftManager.OnChoicesAndContents - Draft Deck ID: 10001, Hero Card = HERO_06",
           "D 00:01:00 SetDraftMode - DRAFTING")
    task.reconcile()
    assert task.progress()["pending"] is True
    assert task.progress()["confirmed"] == 0


@pytest.mark.parametrize("reserved,ids", [(False, ["10001"]), (True, ["10001", "10002"])])
def test_unattributable_new_runs_never_silently_change_ticket_count(task_env, reserved, ids):
    create, append, _, _, _ = task_env
    task = create()
    if reserved:
        task.reserve(28, "使用通票")
    append(*(begin(draft_id) for draft_id in ids))
    with pytest.raises(RuntimeError, match="无法对应"):
        task.reconcile()
    assert task.progress()["confirmed"] == 0
    assert task.progress()["pending"] is reserved


def test_receipt_is_sufficient_when_new_page_has_no_readable_ticket_count(task_env):
    create, append, _, _, _ = task_env
    task = create(target=1)
    task.reserve(28, "使用通票")
    append(begin("10001"), "D 00:01:00 SetDraftMode - DRAFTING")
    task.reconcile()
    assert task.progress()["confirmed"] == 1
    assert task.data["entries"][0]["tickets_after"] is None


def test_post_entry_balance_corroborates_receipt_and_mismatch_stops(task_env):
    create, append, _, _, _ = task_env
    task = create()
    task.reserve(28, "使用通票")
    append(begin("10001"), "D 00:01:00 SetDraftMode - ACTIVE_DRAFT_DECK")
    with pytest.raises(RuntimeError, match="数量"):
        task.corroborate_balance(28)
    assert task.progress()["confirmed"] == 1
    assert task.data["entries"][0]["tickets_after"] is None
    task.corroborate_balance(27)
    assert task.data["entries"][0]["tickets_after"] == 27


def test_rewards_can_return_tickets_without_invalidating_spending(task_env):
    create, append, _, _, _ = task_env
    task = create(target=1)
    task.reserve(28, "使用通票")
    append(begin("10001"), "D 00:01:00 SetDraftMode - IN_REWARDS")
    task.corroborate_balance(28)
    append("D 00:01:10 SetDraftMode - NO_ACTIVE_DRAFT")
    assert task.complete_at_entry() is True
    assert task.progress()["confirmed"] == 1


def test_ten_new_runs_survive_restarts_and_stop_after_last_rewards(task_env):
    create, append, _, data, _ = task_env
    task = create()
    for i in range(10):
        task.reserve(28 - i, "使用通票")
        task.close()
        append(begin(str(10001 + i)), "D 00:01:00 SetDraftMode - ACTIVE_DRAFT_DECK")
        task = create()
        task.reconcile()
        assert task.progress()["confirmed"] == i + 1
        if i < 9:
            assert task.complete_at_entry() is False
        else:
            with pytest.raises(RuntimeError, match="目标"):
                task.reserve(18, "使用通票")
            with pytest.raises(RuntimeError, match="领奖结束"):
                task.complete_at_entry()
        append("D 00:02:00 SetDraftMode - IN_REWARDS")
        if i == 9:
            with pytest.raises(RuntimeError, match="领奖结束"):
                task.complete_at_entry()
        append("D 00:02:10 SetDraftMode - NO_ACTIVE_DRAFT")
    assert task.complete_at_entry() is True
    task.close()
    final = create()
    assert final.progress()["completed"] is True
    assert read_task_progress("test-task", data)["confirmed"] == 10
    with pytest.raises(RuntimeError, match="目标"):
        final.reserve(18, "使用通票")


def test_completed_task_stays_completed_when_another_task_later_creates_a_run(task_env):
    create, append, _, _, _ = task_env
    task = create(target=1)
    task.reserve(28, "使用通票")
    append(begin("10001"), "D 00:01:00 SetDraftMode - NO_ACTIVE_DRAFT")
    assert task.complete_at_entry()
    task.close()
    append(begin("20001"))
    restarted = create(target=1)
    restarted.reconcile()
    assert restarted.progress()["completed"]


def test_new_session_log_receipt_is_found_and_old_run_is_not_recounted(task_env):
    create, _, _, _, install = task_env
    task = create()
    task.reserve(28, "使用通票")
    new_log = install / "Logs" / "Hearthstone_2026_11_16_02_00_00" / "Arena.log"
    new_log.parent.mkdir()
    new_log.write_text(begin("10001") + "\n", encoding="utf-8")
    task.reconcile()
    assert task.progress()["confirmed"] == 1


def test_global_lock_prevents_different_task_ids_from_running_together(task_env):
    create, _, _, _, _ = task_env
    first = create()
    with pytest.raises(RuntimeError, match="另一个进程"):
        create(task_id="second-task")
    first.close()
    second = create(task_id="second-task")
    assert second.progress()["confirmed"] == 0


def test_abrupt_process_exit_releases_os_lock_but_keeps_reservation(task_env):
    create, _, _, data, install = task_env
    source = ("import os,sys; from pathlib import Path; from lushi.arena_task import ArenaTicketTask; "
              "task=ArenaTicketTask(sys.argv[1],'test-task',10,data_root=Path(sys.argv[2])); "
              "task.reserve(28,'使用通票'); os._exit(0)")
    result = subprocess.run([sys.executable, "-c", source, str(install), str(data)],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    restarted = create()
    assert restarted.progress()["pending"] is True
    with pytest.raises(RuntimeError, match="尚未确认"):
        restarted.reserve(28, "使用通票")


def test_target_is_immutable_and_invalid_existing_ledger_is_not_overwritten(task_env):
    create, _, _, data, _ = task_env
    task = create()
    task.close()
    with pytest.raises(ValueError, match="目标不能改变"):
        create(target=2)
    path = task_path("test-task", data)
    path.write_text('{"version": 1}', encoding="utf-8")
    with pytest.raises(ValueError):
        create()
    assert path.read_text(encoding="utf-8") == '{"version": 1}'
    with pytest.raises(ValueError):
        read_task_progress("test-task", data)


@pytest.mark.parametrize("task_id", ["", "../other", "a/b", "a\\b", "a:b", "a" * 65])
def test_task_path_is_confined_to_task_directory(tmp_path, task_id):
    with pytest.raises(ValueError):
        task_path(task_id, tmp_path)


@pytest.mark.parametrize("tickets", [0, -1, True, "28", None])
def test_unverified_balance_cannot_reserve(task_env, tickets):
    create, _, _, _, _ = task_env
    task = create()
    with pytest.raises(ValueError, match="付款凭据"):
        task.reserve(tickets, "使用通票")
    assert task.progress()["pending"] is False


def test_gold_button_or_missing_log_cannot_reserve(task_env):
    create, _, log, _, _ = task_env
    task = create()
    with pytest.raises(ValueError, match="付款凭据"):
        task.reserve(28, "150金币")
    log.unlink()
    with pytest.raises(RuntimeError, match="Arena.log"):
        task.reserve(28, "使用通票")
    assert task.progress()["pending"] is False


@pytest.mark.parametrize("button", ["购买通票", "购买 10 张通票", "通票", "27张通票", "28张通票", "150金币+通票"])
def test_purchase_or_ambiguous_ticket_label_cannot_authorize_spending(task_env, button):
    create, _, _, _, _ = task_env
    task = create()
    with pytest.raises(ValueError, match="付款凭据"):
        task.reserve(28, button)
    assert not task.progress()["pending"]


def test_verified_one_ticket_price_is_separate_from_available_balance(task_env):
    create, _, _, _, _ = task_env
    task = create()
    task.reserve(28, "1通票")
    assert task.data["pending"]["payment_cost"] == 1
    assert task.data["pending"]["tickets_before"] == 28


def test_read_progress_does_not_create_task_or_lock(tmp_path):
    assert read_task_progress("not-started", tmp_path) is None
    assert not (tmp_path / "arena-tasks").exists()
