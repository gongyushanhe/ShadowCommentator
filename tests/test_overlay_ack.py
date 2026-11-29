"""T6 is acknowledged by a real Qt paint, never by queue admission."""

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from shadowcommentator.overlay.window import DanmakuOverlay
from shadowcommentator.ui.panel import ControlPanel


@pytest.fixture
def overlay():
    app = QApplication.instance() or QApplication([])
    window = DanmakuOverlay({"enabled": True})
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def paint(window):
    window.grab()  # Exercises paintEvent; no user screen pixels are read or saved.


def test_right_edge_submission_has_no_ack_until_glyphs_enter_viewport(overlay):
    acks = []
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    assert overlay.add_comment("字形真正出现才确认", trace_id="visible-1", expires_at=time.monotonic() + 3)
    overlay._timer.stop()
    paint(overlay)
    assert acks == []
    overlay._scheduler.items[0].x = overlay.width() / 2
    paint(overlay)
    assert len(acks) == 1 and acks[0][0] == "visible-1"
    assert acks[0][2]["placement_ok"]
    paint(overlay)
    assert len(acks) == 1


def test_expired_before_first_paint_is_dropped_without_ack(overlay, monkeypatch):
    acks, failures = [], []
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    now = time.monotonic()
    assert overlay.add_comment("不可显示过期评论", trace_id="expired-1", expires_at=now + 1)
    overlay._timer.stop()
    overlay._scheduler.items[0].x = 100
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: now + 2)
    paint(overlay)
    assert not acks
    assert overlay.active_count == 0
    assert failures[0][:2] == ("expired-1", "expired")


def test_hidden_overlay_cannot_ack_a_render_to_pixmap(overlay):
    acks = []
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    assert overlay.add_comment("隐藏窗口不会计数", trace_id="hidden")
    overlay._timer.stop()
    overlay._scheduler.items[0].x = 100
    overlay.hide()
    paint(overlay)
    assert not acks


def test_clear_pending_comment_emits_one_terminal_failure(overlay):
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    assert overlay.add_comment("未显示就清空", trace_id="clear-1")
    overlay.clear()
    overlay.clear()
    assert [failure[:2] for failure in failures] == [("clear-1", "cleared")]


def test_cancel_trace_does_not_remove_already_visible_comments(overlay):
    assert overlay.add_comment("已显示应保留", trace_id="keep")
    overlay._timer.stop()
    overlay._scheduler.items[0].x = 100
    paint(overlay)
    assert overlay.add_comment("待显示应移除", trace_id="cancel")
    overlay._timer.stop()
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    overlay.cancel_trace("keep")
    overlay.cancel_trace("cancel")
    assert [item.trace_id for item in overlay._scheduler.items] == ["keep"]
    assert failures[0][:2] == ("cancel", "输出过期")


def test_standalone_and_invalid_target_have_explicit_different_outcomes(overlay):
    overlay.apply_config({"target_hwnd": 0, "overlay_follow_game": True})
    assert overlay.location_status()["standalone"]
    assert overlay.location_status()["placement_ok"]
    assert "独立测试" in overlay.location_status()["reason"]
    overlay.apply_config({"target_hwnd": 0x7FFFFFFF})
    assert not overlay.location_status()["placement_ok"]
    assert not overlay.location_status()["standalone"]
    assert not overlay.add_comment("失效目标不投屏", trace_id="invalid")


def test_position_test_is_centered_and_does_not_enter_normal_lanes(overlay):
    assert overlay.add_position_test()
    item = overlay._position_test_item
    assert item.lane == -1
    assert abs(item.x + item.width / 2 - overlay.width() / 2) < 1
    assert overlay.active_count == 0


def test_capture_and_overlay_selectors_emit_independent_settings():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)),
                         {"overlay_follow_game": True, "monitor_index": 0})
    panel.overlay_target_combo.setCurrentIndex(1)
    action, patch = actions[-1]
    assert action == "settings_changed" and patch["overlay_follow_game"] is False
    assert "overlay_monitor_device" in patch and "monitor_index" not in patch
    panel.update_status({"generated": 10, "shown": 7, "why_silent": "冷却中"})
    panel.update_status({"gpu": "74%"})
    assert panel.diagnostic_labels["why_silent"].text() == "冷却中"
    assert panel.diagnostic_labels["generated"].text() == "10"
    panel.close()
    app.processEvents()
