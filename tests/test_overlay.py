"""Deterministic scheduling and Qt input/style invariants, no game required."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from shadowcommentator.overlay.lanes import LaneScheduler
from shadowcommentator.overlay.window import DanmakuOverlay
from shadowcommentator.ui.panel import ControlPanel


def test_lane_tail_must_clear_before_admission():
    lanes = LaneScheduler(800, lanes=1)
    first = lanes.add("first", 240, "#ffffff")
    assert first is not None
    assert lanes.add("second", 60, "#ffffff") is None
    lanes.advance(2, 150)
    second = lanes.add("second", 60, "#ffffff")
    assert second is not None
    assert first.x + first.width + lanes.gap <= second.x
    lanes.advance(1, 150)
    assert first.x + first.width + lanes.gap <= second.x


def test_items_expire_and_bound_is_enforced():
    lanes = LaneScheduler(800, lanes=20, limit=3)
    for _ in range(3):
        assert lanes.add("bounded", 100, "#ffffff") is not None
    assert lanes.add("extra", 100, "#ffffff") is None
    lanes.advance(10, 150)
    assert not lanes.items


def test_empty_overlay_does_not_run_animation_timer():
    app = QApplication.instance() or QApplication([])
    overlay = DanmakuOverlay({"enabled": True, "font_size": 24})
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert not overlay._timer.isActive()
    assert overlay.add_comment("测试弹幕")
    assert overlay.active_count == 1
    overlay.pause(True)
    assert not overlay.add_comment("暂停时不积压")
    assert not overlay._timer.isActive()
    overlay.pause(False)
    assert overlay._timer.isActive()
    overlay.apply_config({"font_size": 36})
    assert overlay.active_count == 0
    assert overlay._font.pixelSize() == 36
    overlay.apply_config({"enabled": False})
    assert not overlay.add_comment("关闭时不接收")
    assert not overlay.isVisible()
    overlay.close()
    app.processEvents()


def test_panel_emits_flat_patches_and_keeps_partial_status():
    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Microsoft YaHei UI", 10))
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), {})
    panel.controls["density"].setValue(0)
    assert actions[-1] == ("settings_changed", {"density": 0})
    panel.update_status({"model": "模型离线", "capture": "已停止"})
    panel.update_status({"gpu": "12%"})
    assert panel.status_labels["model"].text() == "模型离线"
    long_status = "未安装 qwen3-vl:4b，可切换已有模型；或运行 ollama pull qwen3-vl:4b。"
    panel.update_status({"model": long_status})
    assert panel.status_labels["model"].toolTip() == long_status
    assert len(panel.status_labels["model"].text().splitlines()) <= 3
    panel.show()
    for _ in range(5):
        app.processEvents()
    for update in range(10):
        panel.update_status({"gpu": f"{update}%", "event": "观察已停止"})
        app.processEvents()
    model_label = panel.status_labels["model"]
    assert model_label.height() >= model_label.fontMetrics().lineSpacing() * len(model_label.text().splitlines())
    assert panel.status_labels["event"].y() > model_label.y() + model_label.height()
    panel.manual_input.setText("输入测试")
    panel._manual_comment()
    assert actions[-1] == ("manual_comment", {"text": "输入测试"})
    panel.append_comment("测试", simulated=True)
    assert "【模拟】" in panel.comment_list.item(0).text()
    for _ in range(150):
        panel.append_comment("容量有界")
    assert panel.comment_list.count() == 100
    panel.close()
    app.processEvents()
