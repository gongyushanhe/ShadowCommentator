"""Local companion ACKs are independent of vision, memory and AI budgets."""

import os
import random
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from shadowcommentator.app.main import ApplicationController
from shadowcommentator.comments.companion import CompanionFloor
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Comment
from shadowcommentator.overlay.window import DanmakuOverlay


@pytest.fixture
def controller():
    app = QApplication.instance() or QApplication([])
    instance = ApplicationController.__new__(ApplicationController)
    instance.config = AppConfig(max_comments=8, target_visible=5, speed=105)
    instance.runtime_calls, instance.history, instance.statuses = [], [], []
    instance.runtime = SimpleNamespace(generation=1, scene_revision=0, capture=SimpleNamespace(running=True),
        active_count=0, overlay_snapshot={}, send=lambda *args: instance.runtime_calls.append(args),
        model_ready=False, gpu_hold=True, confidence=0)
    instance.panel = SimpleNamespace(update_status=instance.statuses.append,
                                    append_comment=lambda *args: instance.history.append(args))
    instance.pending_ui, instance.pending_local, instance.pending_companion = {}, {}, {}
    instance.companion_floor = CompanionFloor(random.Random(1))
    instance.paused = False
    instance.overlay = DanmakuOverlay(instance.config.model_dump())
    instance.overlay.comment_visible.connect(instance.on_comment_visible)
    instance.overlay.comment_failed.connect(instance.on_comment_failed)
    app.processEvents()
    yield instance
    instance.overlay.close()
    app.processEvents()


def offer(instance):
    result = instance._update_companion(instance.overlay.occupancy_status())
    instance.overlay._timer.stop()
    return result


def paint_companion(instance):
    for item in instance.overlay._scheduler.items:
        if item.origin == "companion":
            item.x = instance.overlay.width() / 2
    instance.overlay.grab()


def test_zero_confidence_model_failure_gpu_hold_still_allow_local_floor_without_ai_ledger(controller):
    assert offer(controller)
    assert len(controller.pending_companion) == 1
    assert not controller.runtime_calls and not controller.history and not controller.pending_local
    pending = controller.overlay.occupancy_status()
    assert pending["pending_by_origin"]["companion"] == 1
    assert pending["visible_by_origin"]["ai"] == 0
    paint_companion(controller)
    assert controller.companion_floor.shown_count == 1
    assert len(controller.history) == 1 and controller.history[0][0].startswith("【陪聊】")
    assert not controller.pending_companion and not controller.runtime_calls
    controller.on_comment_visible("companion-unknown", time.monotonic(), {})
    assert controller.companion_floor.shown_count == 1
    assert not any("test_overlay" in patch for patch in controller.statuses)
    controller.update_overlay_count()
    assert controller.runtime.overlay_snapshot["visible_by_origin"]["ai"] == 0
    assert controller.runtime.overlay_snapshot["visible_by_origin"]["companion"] == 1
    assert controller.statuses[-1]["overlay"] == "画面AI 0 /目标5 ·陪聊1"


def test_fast_polling_retains_exactly_one_pending_and_target_zero_does_not_disable_floor(controller):
    controller.config.target_visible = 0
    assert offer(controller)
    trace = next(iter(controller.pending_companion))
    for _ in range(20):
        assert not offer(controller)
    assert list(controller.pending_companion) == [trace]
    assert controller.overlay.active_count == 1
    assert controller.companion_floor.shown_count == 0


@pytest.mark.parametrize("condition", ["switch", "stopped", "density", "paused", "disabled", "benchmark"])
@pytest.mark.parametrize("painted", [False, True])
def test_ineligible_clears_only_companion_pending_or_painted(controller, condition, painted):
    assert offer(controller)
    if painted:
        paint_companion(controller)
    assert controller.overlay.add_comment("真实AI", origin="ai")
    assert controller.overlay.add_comment("手动", origin="manual")
    controller.overlay._timer.stop()
    if condition == "switch":
        controller.config.companion_enabled = False
    elif condition == "stopped":
        controller.runtime.capture.running = False
    elif condition == "density":
        controller.config.density = 0
    elif condition == "paused":
        controller.paused = True
    elif condition == "disabled":
        controller.config.enabled = False
    else:
        controller.config.benchmark_mode = "overlay"
    offer(controller)
    assert not controller.pending_companion and controller.companion_floor.pending is None
    assert {item.origin for item in controller.overlay._scheduler.items} == {"ai", "manual"}
    assert not controller.runtime_calls


def test_stale_snapshot_full_capacity_and_minimized_window_do_not_generate_flood(controller):
    stale = controller.overlay.occupancy_status()
    stale["measured_at"] -= 2
    assert not controller._update_companion(stale)
    controller.config.max_comments = 1
    assert controller.overlay.add_comment("手动占满容量", origin="manual")
    assert not offer(controller)
    controller.overlay.clear()
    controller.overlay.showMinimized()
    for _ in range(10):
        assert not offer(controller)
    assert not controller.pending_companion and controller.overlay.active_count == 0


def test_submission_failure_is_isolated_and_backs_off_at_least_one_second(controller, monkeypatch):
    now = [time.monotonic()]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    attempts = []
    monkeypatch.setattr(controller.overlay, "add_comment", lambda *args, **kwargs: attempts.append(kwargs) or False)
    assert offer(controller)
    assert not controller.pending_companion and controller.companion_floor.pending is None
    assert controller.companion_floor.shown_count == 0
    for _ in range(10):
        now[0] += .05
        assert not offer(controller)
    assert len(attempts) == 1
    now[0] += .6
    assert offer(controller)
    assert len(attempts) == 2 and not controller.runtime_calls
    assert not controller.history and not any("test_overlay" in patch for patch in controller.statuses)


def test_scene_invalidation_preserves_nonfactual_companion_and_manual_simulation_sources(controller):
    assert offer(controller)
    paint_companion(controller)
    assert controller.overlay.add_comment("旧AI", origin="ai", scene_revision=0)
    assert controller.overlay.add_comment("手动", origin="manual")
    assert controller.overlay.add_comment("模拟", origin="simulation")
    controller.overlay._timer.stop()
    assert controller.overlay.invalidate_ai_scene(1) == 1
    assert {item.origin for item in controller.overlay._scheduler.items} == {"companion", "manual", "simulation"}
    assert not controller.runtime_calls


def test_manual_and_simulation_do_not_enter_ai_submitted_or_visible_routing(controller):
    controller.display_comment(Comment("手动", origin="manual", trace_id="manual-input"))
    controller.display_comment(Comment("模拟", simulated=True, origin="simulation", trace_id="simulation-input"))
    controller.overlay._timer.stop()
    assert not controller.pending_ui and len(controller.pending_local) == 2
    assert {item.origin for item in controller.overlay._scheduler.items} == {"manual", "simulation"}
    assert not controller.runtime_calls


def test_coverage_uses_last_ai_or_companion_exit_and_ai_prefetch_ignores_other_origins(controller):
    positions = {"ai": 300, "companion": 50, "manual": 600, "simulation": 500}
    for origin in positions:
        assert controller.overlay.add_comment(origin, origin=origin)
        controller.overlay._scheduler.items[-1].x = positions[origin]
    controller.overlay._timer.stop()
    controller.overlay.grab()
    snapshot = controller.overlay.occupancy_status()
    distances = {item.origin: (item.x + item.width + 4) / 105 for item in controller.overlay._scheduler.items}
    assert snapshot["coverage_seconds"] == pytest.approx(max(distances["ai"], distances["companion"]))
    assert snapshot["ai_next_exit_seconds"] == pytest.approx(distances["ai"])
    assert snapshot["next_exit_seconds"] == pytest.approx(min(distances.values()))
    assert snapshot["visible_by_origin"] == dict.fromkeys(positions, 1)
    assert snapshot["pending_by_origin"] == dict.fromkeys(positions, 0)


def test_clear_origin_removes_painted_and_pending_without_duplicate_terminal_ack(controller):
    overlay = controller.overlay
    assert overlay.add_comment("已绘制陪聊", origin="companion", trace_id="shown")
    overlay._scheduler.items[-1].x = 100
    overlay._timer.stop()
    overlay.grab()
    assert overlay.add_comment("待绘制陪聊", origin="companion", trace_id="pending")
    assert overlay.add_comment("真实AI", origin="ai")
    overlay._timer.stop()
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    assert overlay.clear_origin("companion") == 2
    assert overlay.clear_origin("companion") == 0
    assert [item.origin for item in overlay._scheduler.items] == ["ai"]
    assert [(trace, reason) for trace, reason, _ in failures] == [("pending", "origin_cleared")]
