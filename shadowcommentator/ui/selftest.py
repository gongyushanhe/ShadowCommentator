"""Run the real native UI without a game or model; stores only our panel image.

python -m shadowcommentator.ui.selftest --output artifacts/panel-ui.png
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from shadowcommentator.overlay.window import DanmakuOverlay
from shadowcommentator.ui.panel import ControlPanel


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("artifacts/panel-ui.png"))
    parser.add_argument("--seconds", type=float, default=3)
    args = parser.parse_args()
    app = QApplication([])
    app.setFont(QFont("Microsoft YaHei UI", 10))
    settings = {"density": 45, "font_size": 26, "opacity": 90, "speed": 140,
                "max_comments": 12, "monitor_index": 0, "enabled": True}
    actions = []
    overlay = DanmakuOverlay(settings)
    panel = ControlPanel(lambda action, payload: actions.append((action, payload)), settings)
    panel.update_status({"model": "未安装 qwen3-vl:4b，可切换已有模型；或手动运行 ollama pull qwen3-vl:4b 安装后重新检查。",
                         "capture": "已停止 · 无截图",
                         "gpu": "未读取", "memory": "未读取", "governor": "平衡",
                         "event": "模拟模式 · 不保存玩家成绩",
                         "platform": "Windows 10 · 原生 Qt 控件自测"})
    panel.show()

    def snapshot():
        overlay.add_comment("【模拟】影随你行，弹幕作陪", "#e8c37b")
        overlay.add_comment("【模拟】这条消息不会写入真实死亡记录", "#8fdbad")
        panel.append_comment("覆盖层测试已发送", simulated=True)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if not panel.grab().save(str(args.output)):
            raise RuntimeError("面板截图保存失败")
        args.output.with_suffix(".json").write_text(json.dumps({
            "native_status": overlay.native_status,
            "overlay_size": [overlay.width(), overlay.height()],
            "panel_size": [panel.width(), panel.height()],
            "screen_count": len(app.screens()), "active_comments": overlay.active_count,
            "capture_performed": False, "model_called": False,
        }, ensure_ascii=False, indent=2), encoding="utf-8")

    QTimer.singleShot(250, snapshot)
    QTimer.singleShot(int(args.seconds * 1000), app.quit)
    app.aboutToQuit.connect(overlay.close)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
