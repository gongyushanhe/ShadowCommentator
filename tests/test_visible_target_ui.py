"""Target/focus settings restore and emit flat patches without private data."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from shadowcommentator.ui.panel import ControlPanel


def test_target_and_focus_controls_restore_and_emit_their_own_fields():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)),
                         {"target_visible": 5, "vision_focus": "action"})
    target = panel.controls["target_visible"]
    focus = panel.controls["vision_focus"]
    assert (target.minimum(), target.maximum(), target.value()) == (0, 12, 5)
    assert target.specialValueText() == "原节奏"
    assert focus.currentData() == "action"
    target.setValue(0)
    assert actions[-1] == ("settings_changed", {"target_visible": 0})
    focus.setCurrentIndex(focus.findData("full"))
    assert actions[-1] == ("settings_changed", {"vision_focus": "full"})
    panel.close()
    app.processEvents()


def test_target_diagnostics_survive_unrelated_runtime_updates():
    app = QApplication.instance() or QApplication([])
    panel = ControlPanel(lambda *args: None, {})
    panel.update_status({"target_visible": 5, "visible_now": 2, "queued_comments": 1,
                         "shortfall_reason": "没有有效的新画面内容"})
    panel.update_status({"gpu": "74%", "model": "已连接 · 模型就绪"})
    assert panel.diagnostic_labels["target_visible"].text() == "5"
    assert panel.diagnostic_labels["visible_now"].text() == "2"
    assert panel.diagnostic_labels["queued_comments"].text() == "1"
    assert panel.diagnostic_labels["shortfall_reason"].toolTip() == "没有有效的新画面内容"
    assert panel.controls["target_visible"].value() == 0
    assert panel.controls["vision_focus"].currentData() == "full"
    panel.close()
    app.processEvents()


def test_companion_switch_defaults_on_restores_and_does_not_change_ai_target():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), {"target_visible": 0})
    assert panel.controls["companion_enabled"].isChecked()
    panel.controls["companion_enabled"].setChecked(False)
    assert actions[-1] == ("settings_changed", {"companion_enabled": False})
    assert panel.controls["target_visible"].value() == 0
    panel.update_status({"companion_shown": 2, "companion_status": "陪聊已实际显示"})
    panel.update_status({"gpu": "99%"})
    assert panel.diagnostic_labels["companion_shown"].text() == "2"
    assert panel.diagnostic_labels["companion_status"].toolTip() == "陪聊已实际显示"
    panel.close()
    restored = ControlPanel(lambda *args: None, {"companion_enabled": False})
    assert not restored.controls["companion_enabled"].isChecked()
    restored.close()
    app.processEvents()
