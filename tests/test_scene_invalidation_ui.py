"""Scene-bound AI is retractable; local and legacy comments keep their route."""

import os
import time
from dataclasses import asdict
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from shadowcommentator.app.main import ApplicationController
from shadowcommentator.contracts import Comment
from shadowcommentator.overlay.window import DanmakuOverlay


@pytest.fixture
def overlay():
    app = QApplication.instance() or QApplication([])
    window = DanmakuOverlay({"enabled": True, "speed": 105})
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


def comment(trace_id, revision, *, simulated=False):
    values = asdict(Comment("当前画面中的敌人", trace_id=trace_id, simulated=simulated))
    values["scene_revision"] = revision
    return SimpleNamespace(**values)


def controller(revision=0):
    app = ApplicationController.__new__(ApplicationController)
    app.pending_ui, app.pending_local = {}, {}
    app.sent, app.history, app.statuses, app.submissions, app.invalidations = [], [], [], [], []
    app.runtime = SimpleNamespace(generation=7, scene_revision=revision,
                                  send=lambda *args: app.sent.append(args))
    app.panel = SimpleNamespace(append_comment=lambda *args: app.history.append(args),
                                update_status=app.statuses.append)
    app.location = {"placement_ok": True, "standalone": False, "target_monitor": "TEST_SCREEN"}
    app.overlay = SimpleNamespace(location_status=lambda: app.location,
        add_comment=lambda *args, **kwargs: app.submissions.append((args, kwargs)) or True,
        invalidate_ai_scene=app.invalidations.append, cancel_trace=lambda *args: None)
    return app


def test_old_scene_signal_waiting_in_ui_queue_never_enters_overlay():
    app = controller(revision=1)
    app.display_comment(comment("scene-0", 0))
    assert not app.submissions and not app.pending_ui and not app.history
    assert app.sent[-1] == ("comment_failed", {"trace_id": "scene-0", "reason": "场景已失效"})


def test_current_scene_provenance_reaches_overlay_but_simulated_and_legacy_are_untagged():
    app = controller(revision=2)
    app.display_comment(comment("current", 2))
    assert app.submissions[-1][1]["scene_revision"] == 2
    app.display_comment(comment("simulated", 0, simulated=True))
    assert app.submissions[-1][1]["scene_revision"] is None
    app.display_comment(comment("legacy-target-zero", None))
    assert app.submissions[-1][1]["scene_revision"] is None


def test_late_old_paint_ack_is_not_recorded_as_current_scene_output():
    app = controller(revision=0)
    app.display_comment(comment("in-flight", 0))
    app.runtime.scene_revision = 1
    app.on_comment_visible("in-flight", time.monotonic(), app.location)
    assert not app.history and not app.pending_ui
    assert app.invalidations == [1]
    assert app.sent[-1][0] == "comment_failed"
    assert app.sent[-1][1]["reason"] == "场景已失效"


def test_out_of_order_invalidation_uses_runtime_revision_and_never_rolls_back():
    app = controller(revision=3)
    app.pending_ui["older"] = (comment("older", 2), 7)
    app.pending_ui["legacy"] = (comment("legacy", None), 7)
    app.on_scene_invalidated(1)
    assert app.invalidations[-1] == 3
    assert "older" not in app.pending_ui and "legacy" in app.pending_ui
    app.runtime.scene_revision = 2  # Defensive regression: UI's known revision still wins.
    app.on_scene_invalidated(0)
    assert app.invalidations[-1] == 3


def test_already_painted_old_ai_is_removed_but_manual_simulated_and_current_remain(overlay, monkeypatch):
    assert overlay.add_comment("旧场景AI", trace_id="old-shown", scene_revision=0)
    assert overlay.add_comment("手动完整滚出", trace_id="manual")
    assert overlay.add_comment("模拟完整滚出", trace_id="simulated")
    assert overlay.add_comment("新场景AI", trace_id="current", scene_revision=1)
    overlay._timer.stop()
    for item in overlay._scheduler.items:
        item.x = overlay.width() / 2
    overlay.grab()
    assert all(item.acknowledged for item in overlay._scheduler.items)
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    hwnd, geometry = int(overlay.winId()), overlay.geometry()
    monkeypatch.setattr(overlay, "activateWindow", lambda: pytest.fail("不应激活覆盖层"))
    monkeypatch.setattr(overlay, "setFocus", lambda *args: pytest.fail("不应抢夺焦点"))
    assert overlay.invalidate_ai_scene(1) == 1
    assert overlay.scene_retracted_count == 1
    assert {item.trace_id for item in overlay._scheduler.items} == {"manual", "simulated", "current"}
    assert overlay.invalidate_ai_scene(2) == 1
    assert overlay.scene_retracted_count == 2
    assert {item.trace_id for item in overlay._scheduler.items} == {"manual", "simulated"}
    assert failures == []
    assert int(overlay.winId()) == hwnd and overlay.geometry() == geometry
    assert overlay.invalidate_ai_scene(0) == 0
    assert overlay.invalidate_ai_scene(1) == 0
    assert overlay.invalidate_ai_scene(2) == 0
    assert overlay.scene_retracted_count == 2
    assert {item.trace_id for item in overlay._scheduler.items} == {"manual", "simulated"}


def test_pending_scene_ai_gets_one_failure_and_late_old_admission_is_rejected(overlay):
    failures = []
    overlay.comment_failed.connect(lambda *args: failures.append(args))
    assert overlay.add_comment("旧场景待入场", trace_id="pending", scene_revision=0)
    overlay._timer.stop()
    overlay.invalidate_ai_scene(1)
    overlay.invalidate_ai_scene(0)
    assert [(trace, reason) for trace, reason, _ in failures] == [("pending", "场景已失效")]
    assert not overlay.add_comment("迟到的旧场景", trace_id="late", scene_revision=0)
    assert failures[-1][:2] == ("late", "场景已失效")
    assert overlay.add_comment("迟到的legacy不绑定场景", trace_id="legacy")
    assert overlay.add_comment("新场景正常入场", trace_id="new", scene_revision=1)


def test_older_fake_runtime_without_scene_field_still_accepts_comments():
    app = controller()
    del app.runtime.scene_revision
    app.display_comment(Comment("兼容既有测试", trace_id="old-adapter"))
    assert app.submissions and app.submissions[-1][1]["scene_revision"] is None
