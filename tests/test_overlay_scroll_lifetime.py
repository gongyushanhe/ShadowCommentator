"""Normal comments have one direction and complete their route after first paint."""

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
    window = DanmakuOverlay({"enabled": True, "speed": 105})
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def test_lane_positions_only_decrease_and_release_only_after_left_tail_exits():
    lanes = LaneScheduler(1920, 1)
    item = lanes.add("完整穿过屏幕", 200, "#ffffff")
    positions = [item.x]
    for _ in range(2400):
        lanes.advance(1 / 60, 105)
        positions.append(item.x)
        if item.x + item.width >= -4:
            assert item in lanes.items
        else:
            assert item not in lanes.items
            break
    assert positions[0] > 1920
    assert all(after < before for before, after in zip(positions, positions[1:]))
    assert item.x + item.width < -4


def test_negative_speed_and_backwards_clock_never_reverse_scroll():
    lanes = LaneScheduler(1920, 1)
    item = lanes.add("不能倒退", 200, "#ffffff")
    original = item.x
    lanes.advance(1, -105)
    lanes.advance(-1, 105)
    lanes.advance(-1, -105)
    assert item.x == original


def test_acknowledged_comment_survives_model_deadline_until_completely_offscreen(overlay, monkeypatch):
    now = time.monotonic()
    assert overlay.add_comment("TTL只限制第一次显示", trace_id="complete-route", expires_at=now + 1)
    overlay._timer.stop()
    item = overlay._scheduler.items[0]
    overlay._scheduler.advance(.5, 105)
    overlay.grab()
    assert item.acknowledged
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: now + 10)
    overlay._prune_expired(now + 10)
    assert item in overlay._scheduler.items
    original = item.x
    overlay._scheduler.advance(1, 105)
    overlay.grab()
    assert item in overlay._scheduler.items and item.x < original
    distance_to_exit = item.x + item.width + 5
    overlay._scheduler.advance(distance_to_exit / 105, 105)
    assert item not in overlay._scheduler.items


def test_expired_before_admission_or_first_paint_still_never_displays(overlay, monkeypatch):
    now = time.monotonic()
    failures, acks = [], []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    overlay.comment_visible.connect(lambda *args: acks.append(args))
    assert not overlay.add_comment("已经过期", trace_id="old", expires_at=now - 1)
    assert overlay.add_comment("还未绘制", trace_id="pending", expires_at=now + 1)
    overlay._timer.stop()
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: now + 2)
    overlay.grab()
    assert not acks and overlay.active_count == 0
    assert [(trace, reason) for trace, reason, _ in failures] == [("old", "expired"), ("pending", "expired")]


@pytest.mark.parametrize("color", [None, "#8fdbad", "#e8c37b", "#f7a783", "#8fcddd", "#eac882", "#adcce4", "invalid"])
def test_every_style_color_is_rendered_as_white(overlay, color):
    assert overlay.add_comment("白色文字", color=color)
    assert overlay._scheduler.items[-1].color == "#ffffff"
    assert overlay.add_position_test()
    assert overlay._position_test_item.color == "#ffffff"


def test_pause_does_not_consume_distance_or_kill_an_acknowledged_scroll(overlay, monkeypatch):
    now = time.monotonic()
    assert overlay.add_comment("暂停后继续完整滚动", trace_id="paused", expires_at=now + 1)
    overlay._timer.stop()
    item = overlay._scheduler.items[0]
    overlay._scheduler.advance(.5, 105)
    overlay.grab()
    assert item.acknowledged
    overlay.pause(True)
    original = item.x
    monkeypatch.setattr("shadowcommentator.overlay.window.time.monotonic", lambda: now + 50)
    overlay._tick()
    assert item.x == original and item in overlay._scheduler.items
