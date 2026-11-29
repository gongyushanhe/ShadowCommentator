"""Local test visibility and truthful terminal outcomes; automatic entry stays unchanged."""

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from shadowcommentator.overlay.lanes import LaneScheduler
from shadowcommentator.overlay.window import DanmakuOverlay


@pytest.fixture
def overlay():
    app = QApplication.instance() or QApplication([])
    window = DanmakuOverlay({"enabled": True})
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def test_default_and_legacy_start_visible_both_enter_at_right_edge(overlay):
    assert overlay.add_comment("默认仍从右侧进入")
    first = overlay._scheduler.items[-1]
    assert first.x > overlay.width()
    assert overlay.add_comment("手动也从屏幕最右进入", start_visible=True)
    second = overlay._scheduler.items[-1]
    assert second.lane != first.lane
    assert second.x > overlay.width()


def test_legacy_visible_alias_uses_normal_right_entry_and_spacing():
    lanes = LaneScheduler(800, lanes=1)
    current = lanes.add("仍在轨道上", 100, "#ffffff")
    current.x = 750
    assert lanes.add_visible("中途不可插入", 100, "#ffffff") is None
    assert len(lanes.items) == 1
    lanes.clear()
    item = lanes.add_visible("安全空轨道", 100, "#ffffff")
    assert item.x > lanes.width


def test_local_visible_entry_rejects_full_lanes_and_does_not_queue(overlay):
    overlay._scheduler = LaneScheduler(overlay.width(), lanes=1)
    assert overlay.add_comment("已占轨", start_visible=True)
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    assert not overlay.add_comment("不可排队", trace_id="full", start_visible=True)
    assert overlay.active_count == 1
    assert failures[0][:2] == ("full", "lanes_full")


def test_local_comment_acks_only_after_entering_from_right(overlay):
    acks = []
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    assert overlay.add_comment("本地测试", trace_id="local", start_visible=True)
    overlay._timer.stop()
    assert acks == []
    overlay.grab()
    assert acks == []
    overlay._scheduler.advance(.5, 105)
    overlay.grab()
    assert len(acks) == 1 and acks[0][0] == "local"


def test_position_trace_retains_five_seconds_and_acks_once_after_paint(overlay):
    acks, failures = [], []
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    started = time.monotonic()
    assert overlay.add_position_test(trace_id="position")
    overlay._timer.stop()
    assert 4.9 <= overlay._position_test_item.expires_at - started <= 5.1
    assert not acks
    overlay.grab()
    overlay.grab()
    assert len(acks) == 1 and acks[0][0] == "position"
    overlay.clear()
    assert not failures


def test_position_trace_reports_disabled_and_placement_failure(overlay):
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    overlay.apply_config({"enabled": False})
    assert not overlay.add_position_test(trace_id="disabled")
    assert failures[-1][:2] == ("disabled", "disabled")
    overlay.apply_config({"enabled": True, "target_hwnd": 0x7FFFFFFF, "overlay_follow_game": True})
    assert not overlay.add_position_test(trace_id="unplaced")
    assert failures[-1][:2] == ("unplaced", "placement_failed")
    assert not failures[-1][2]["placement_ok"]


def test_position_trace_clear_and_expire_before_ack_are_failures(overlay, monkeypatch):
    failures, acks = [], []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    assert overlay.add_position_test(trace_id="cleared")
    overlay._timer.stop()
    overlay.clear()
    assert failures[-1][:2] == ("cleared", "cleared")
    assert overlay.add_position_test(trace_id="expired")
    overlay._timer.stop()
    expiration = overlay._position_test_item.expires_at
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: expiration + 1)
    overlay.grab()
    assert failures[-1][:2] == ("expired", "expired")
    assert overlay._position_test_item is None
    assert not acks


def test_position_trace_replacement_and_cancel_emit_terminal_failures(overlay):
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    assert overlay.add_position_test(trace_id="first")
    assert overlay.add_position_test(trace_id="second")
    assert failures[-1][:2] == ("first", "replaced")
    overlay.cancel_trace("second", "本地回执超时")
    assert failures[-1][:2] == ("second", "本地回执超时")
    assert overlay._position_test_item is None
