"""GUI-thread occupancy measures actual acknowledged glyphs, not submissions."""

import os
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from shadowcommentator.app.main import ApplicationController
from shadowcommentator.overlay.window import DanmakuOverlay


@pytest.fixture
def overlay():
    app = QApplication.instance() or QApplication([])
    window = DanmakuOverlay({"enabled": True, "speed": 105, "max_comments": 8})
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def enter_and_paint(window):
    item = window._scheduler.items[-1]
    item.x = window.width() / 2
    window.grab()
    return item


def test_pending_right_edge_and_unacknowledged_inside_glyphs_are_not_visible(overlay):
    assert overlay.add_comment("尚未进入", trace_id="pending")
    overlay._timer.stop()
    pending = overlay.occupancy_status()
    assert (pending["active"], pending["visible"], pending["pending"]) == (1, 0, 1)
    assert pending["next_exit_seconds"] is None
    overlay._scheduler.items[-1].x = overlay.width() / 2
    assert overlay.occupancy_status()["visible"] == 0
    overlay.grab()
    snapshot = overlay.occupancy_status()
    assert (snapshot["active"], snapshot["visible"], snapshot["pending"]) == (1, 1, 0)
    assert snapshot["capacity"] == 8 and not snapshot["paused"]
    assert snapshot["next_exit_seconds"] > 0 and isinstance(snapshot["measured_at"], float)


def test_position_marker_is_not_a_normal_comment_or_visible_target_slot(overlay):
    assert overlay.add_position_test(trace_id="position")
    overlay._timer.stop()
    overlay.grab()
    snapshot = overlay.occupancy_status()
    assert (snapshot["active"], snapshot["visible"], snapshot["pending"]) == (0, 0, 0)
    assert snapshot["next_exit_seconds"] is None


def test_acknowledgement_alone_is_insufficient_when_glyphs_no_longer_intersect(overlay):
    assert overlay.add_comment("已经绘制", trace_id="once")
    overlay._timer.stop()
    item = enter_and_paint(overlay)
    assert overlay.occupancy_status()["visible"] == 1
    item.x = -item.width - 20
    snapshot = overlay.occupancy_status()
    assert snapshot["active"] == 1 and snapshot["visible"] == 0
    assert snapshot["next_exit_seconds"] is None


def test_hidden_and_minimized_overlays_do_not_report_visible_glyphs(overlay):
    assert overlay.add_comment("窗口状态影响可见数", trace_id="state")
    overlay._timer.stop()
    enter_and_paint(overlay)
    assert overlay.occupancy_status()["visible"] == 1
    overlay.showMinimized()
    assert overlay.occupancy_status()["visible"] == 0
    overlay.hide()
    assert overlay.occupancy_status()["visible"] == 0


def test_expired_unacknowledged_items_do_not_create_target_debt(overlay, monkeypatch):
    now = time.monotonic()
    assert overlay.add_comment("待显示但即将过期", trace_id="expired", expires_at=now + 1)
    overlay._timer.stop()
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: now + 2)
    snapshot = overlay.occupancy_status()
    assert snapshot["active"] == snapshot["visible"] == snapshot["pending"] == 0
    assert failures[0][:2] == ("expired", "expired")


def test_snapshot_reports_paused_and_nearest_exit_without_consuming_distance(overlay):
    assert overlay.add_comment("暂停不消耗距离", trace_id="paused")
    overlay._timer.stop()
    item = enter_and_paint(overlay)
    overlay.pause(True)
    x = item.x
    snapshot = overlay.occupancy_status()
    expected = max(0, (item.x + item.width + 4) / 105)
    assert snapshot["paused"] and snapshot["visible"] == 1
    assert snapshot["next_exit_seconds"] == pytest.approx(expected)
    assert item.x == x


def test_controller_publishes_detached_plain_snapshot_and_requested_target():
    controller = ApplicationController.__new__(ApplicationController)
    old_snapshot = {"visible": 0}
    controller.runtime = SimpleNamespace(active_count=0, overlay_snapshot=old_snapshot, generation=1)
    controller.pending_ui, controller.pending_local = {}, {}
    snapshot = {"visible": 2, "active": 4, "pending": 2, "capacity": 3,
                "next_exit_seconds": 5.0, "measured_at": 100.0, "paused": False}
    controller.overlay = SimpleNamespace(active_count=4, occupancy_status=lambda: snapshot,
        location_status=lambda: {"game_monitor": "DISPLAY2", "target_monitor": "DISPLAY2"},
        native_status={"exclude_from_capture": True})
    controller.config = SimpleNamespace(capture_exclusion_verified=True, target_visible=5, max_comments=3)
    statuses = []
    controller.panel = SimpleNamespace(update_status=statuses.append)
    controller.update_overlay_count()
    assert controller.runtime.active_count == 4
    assert controller.runtime.overlay_snapshot == snapshot
    assert controller.runtime.overlay_snapshot is not snapshot
    assert controller.runtime.overlay_snapshot is not old_snapshot
    assert old_snapshot == {"visible": 0}
    assert statuses[-1]["overlay"] == "画面AI 2 /目标5 ·陪聊0"
    controller.config.target_visible = 0
    controller.update_overlay_count()
    assert statuses[-1]["overlay"] == "画面AI 2 /目标0 ·陪聊0"
