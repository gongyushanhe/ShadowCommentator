"""The local test result remains next to its input across runtime updates."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton

from shadowcommentator.ui.panel import ControlPanel


def test_manual_feedback_is_plain_text_wrapped_and_persistent():
    app = QApplication.instance() or QApplication([])
    panel = ControlPanel(lambda *args: None, {})
    label = panel.test_overlay_feedback
    assert "从右进入" in label.text() and "向左完整离屏" in label.text()
    assert "定位提示" in label.text() and "中央显示5秒" in label.text()
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.wordWrap()
    panel.update_status({"test_overlay": "等待覆盖层绘制回执…"})
    panel.update_status({"gpu": "74%", "event": "UNKNOWN"})
    assert label.text() == "等待覆盖层绘制回执…"
    literal = "已绘制 · <b>屏幕 1</b>，不代表已确认肉眼可见"
    panel.update_status({"test_overlay": literal})
    panel.update_status({"why_silent": "冷却中", "calls_per_minute": 2})
    assert label.text() == literal
    assert panel._status["test_overlay"] == literal
    panel.close()
    app.processEvents()


def test_position_test_button_is_beside_manual_input_and_emits_existing_action():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), {})
    page = panel.manual_input.parentWidget()
    buttons = [button for button in page.findChildren(QPushButton)
               if button.text() == "定位提示（居中5秒）"]
    assert len(buttons) == 1
    assert any(button.text() == "发送滚动测试" for button in page.findChildren(QPushButton))
    buttons[0].click()
    assert actions[-1] == ("test_overlay_position", {})
    panel.manual_input.setText("手动测试")
    panel._manual_comment()
    assert actions[-1] == ("manual_comment", {"text": "手动测试"})
    panel.close()
    app.processEvents()


def test_remote_streaming_checkbox_emits_persistent_setting_and_restores():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)),
                         {"remote_streaming": True})
    assert panel.remote_streaming_check.isChecked()
    panel.remote_streaming_check.setChecked(False)
    assert actions[-1] == ("settings_changed", {"remote_streaming": False})
    panel.close()
    app.processEvents()
