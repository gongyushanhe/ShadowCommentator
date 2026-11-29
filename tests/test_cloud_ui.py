"""Cloud controls never place a secret into persisted settings patches."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit
from shadowcommentator.ui.panel import ControlPanel


def test_cloud_requires_explicit_action_and_hides_session_key():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), {})
    assert panel.controls["ai_mode"].currentData() == "local"
    assert panel.cloud_key_input.echoMode() == QLineEdit.EchoMode.Password
    assert not actions
    panel.cloud_key_input.setText("test-secret")
    panel._enable_cloud()
    assert not actions
    panel.controls["ai_mode"].setCurrentIndex(panel.controls["ai_mode"].findData("deepseek"))
    assert actions[-1] == ("settings_changed", {"ai_mode": "deepseek"})
    panel._enable_cloud()
    assert actions[-1] == ("cloud_enable", {"api_key": "test-secret"})
    assert not panel.cloud_key_input.text()
    assert "test-secret" not in str(panel.settings)
    panel._disable_cloud()
    assert actions[-1] == ("cloud_disable", {})
    panel.close()
    app.processEvents()


def test_cloud_options_emit_individual_patches_and_status():
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), {})
    edge = panel.controls["cloud_image_long_edge"]
    edge.setCurrentIndex(edge.findData(800))
    assert actions[-1] == ("settings_changed", {"cloud_image_long_edge": 800})
    assert panel.controls["cloud_limit_per_minute"].maximum() == 60
    assert panel.controls["cloud_limit_per_hour"].maximum() == 3600
    assert panel.controls["cloud_limit_per_day"].maximum() == 10000
    assert panel.controls["cloud_daily_budget_cny"].minimum() > 0
    panel.controls["ai_mode"].setCurrentIndex(panel.controls["ai_mode"].findData("deepseek"))
    panel._check_cloud_preparation()
    assert actions[-1] == ("check_model", {})
    panel.update_status({"cloud_status": "测试中", "cloud_usage": "用量未知"})
    assert panel.cloud_status_label.text() == "测试中"
    assert panel.cloud_usage_label.text() == "用量未知"
    panel.update_status({"max_latency": "2.500 秒", "timeout_count": 3, "expired_count": 2})
    assert panel.diagnostic_labels["max_latency"].toolTip() == "2.500 秒"
    assert panel.diagnostic_labels["timeout_count"].toolTip() == "3"
    assert panel.diagnostic_labels["expired_count"].toolTip() == "2"
    panel.close()
    app.processEvents()
