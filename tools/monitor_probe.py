"""Native dual-monitor routing probe using only a target window we create.

No game/user windows are moved and no user screen images are saved.
The resulting JSON is native placement/paint evidence, not game latency evidence.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from shadowcommentator.overlay import monitors
from shadowcommentator.overlay.window import DanmakuOverlay


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("artifacts/monitor-probe.json"))
    args = parser.parse_args()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        raise SystemExit("本探针必须使用真实 Windows Qt 后端；不能用 offscreen 代替原生验收。")
    connected = monitors.enumerate_monitors()
    if len(connected) < 2:
        raise SystemExit("当前不足两块已连接显示器；双屏场景须人工验收。")
    report = {"kind": "self_created_window_monitor_probe", "real_game": False,
              "saved_user_frames": False, "monitors": [asdict(monitor) for monitor in connected],
              "qt_screens": [{"name": screen.name(), "ratio": screen.devicePixelRatio(),
                              "geometry": [screen.geometry().x(), screen.geometry().y(),
                                           screen.geometry().width(), screen.geometry().height()]}
                             for screen in app.screens()], "cases": [], "acks": [], "failures": []}
    target = QWidget()
    target.setWindowTitle("ShadowCommentator · 自建显示器定位验收窗口")
    layout = QVBoxLayout(target)
    layout.addWidget(QLabel("这是本软件创建的显示器测试窗口。\n不会移动真实游戏，也不会保存用户屏幕。"))
    target.resize(640, 360)
    target.show()
    target_hwnd = int(target.winId())
    overlay = DanmakuOverlay({"target_hwnd": target_hwnd, "overlay_follow_game": True,
                              "font_size": 28, "speed": 140, "enabled": True})
    overlay.comment_visible.connect(lambda trace_id, when, where: report["acks"].append(
        {"trace_id": trace_id, "visible_at": when, "location": where}))
    overlay.comment_failed.connect(lambda trace_id, reason, where: report["failures"].append(
        {"trace_id": trace_id, "reason": reason, "location": where}))

    def move_target(monitor):
        screen = monitors.match_screen(monitor.device, app.screens(), connected)
        if screen is None:
            raise RuntimeError(f"Qt 无法映射自建窗口目标 {monitor.device}")
        target.windowHandle().setScreen(screen)
        left, top, _, _ = monitor.physical_rect
        user = monitors._user_api()
        if not user.SetWindowPos(target_hwnd, None, left + 80, top + 80,
                                 min(640, monitor.width - 100), min(360, monitor.height - 100), 0x10):
            raise RuntimeError("移动自建窗口失败")

    steps = [("auto_screen_1", connected[0], None), ("auto_screen_2", connected[1], None),
             ("auto_move_back", connected[0], None),
             ("manual_screen_2_game_screen_1", connected[0], connected[1]),
             ("manual_screen_1_game_screen_2", connected[1], connected[0])]
    index = 0

    def finish():
        invalid = 0x7FFFFFFF
        overlay.apply_config({"target_hwnd": invalid, "overlay_follow_game": True})
        state = overlay.location_status()
        report["cases"].append({"name": "invalid_target", "location": state,
                                 "passed": not state["placement_ok"] and not overlay.add_comment("不可投屏")})
        overlay.apply_config({"target_hwnd": 0, "overlay_follow_game": True,
                               "overlay_monitor_device": connected[0].device})
        state = overlay.location_status()
        report["cases"].append({"name": "standalone_position_test", "location": state,
                                 "passed": state["placement_ok"] and state["standalone"] and overlay.add_position_test()})
        report["native_status"] = overlay.native_status
        report["passed"] = all(case["passed"] for case in report["cases"]) and len(report["acks"]) == len(steps)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"passed": report["passed"], "cases": len(report["cases"]),
                          "visible_acks": len(report["acks"]), "output": str(args.output)}, ensure_ascii=False))
        overlay.close()
        target.close()
        app.quit()

    def run_step():
        nonlocal index
        if index >= len(steps):
            finish()
            return
        name, game_screen, manual_screen = steps[index]
        move_target(game_screen)
        overlay.apply_config({"overlay_follow_game": manual_screen is None,
                               "overlay_monitor_device": manual_screen.device if manual_screen else ""})
        expected = manual_screen or game_screen

        def after_follow():
            state = overlay.location_status()
            submitted = overlay.add_comment(f"【定位测试】{name}", trace_id=name, expires_at=time.monotonic() + 2)
            overlay.add_position_test()

            def record():
                nonlocal index
                observed = overlay.location_status()
                ack = next((ack for ack in report["acks"] if ack["trace_id"] == name), None)
                report["cases"].append({"name": name, "location": observed, "submitted": submitted,
                    "paint_ack": ack is not None, "expected_device": expected.device,
                    "passed": bool(observed["placement_ok"] and observed["native_verified"]
                                   and observed["device"] == expected.device
                                   and tuple(observed["readback_rect"]) == expected.physical_rect
                                   and ack and ack["location"]["device"] == expected.device)})
                overlay.clear()
                index += 1
                QTimer.singleShot(50, run_step)

            QTimer.singleShot(180, record)

        QTimer.singleShot(400, after_follow)

    QTimer.singleShot(400, run_step)
    QTimer.singleShot(20000, app.quit)
    app.exec()
    return 0 if report.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
