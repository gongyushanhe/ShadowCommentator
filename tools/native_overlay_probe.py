"""可选真实桌面集成测试；仅向本测试自己的窗口发送点击和一个字母。

请在未锁屏的 Windows 桌面运行。测试不读取或操作任何其它应用。
"""
import ctypes
from ctypes import wintypes
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QObject, QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget
from shadowcommentator.overlay.window import DanmakuOverlay


def write_report(report, manual=False):
    output = Path('artifacts/native-overlay-manual.json' if manual else 'artifacts/native-overlay-probe.json')
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


class MovementCounter(QObject):
    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseMove:
            self.count += 1
        return False


def manual_probe(app, target, button, editor, clicked, user, seconds):
    """No input injection; the user operates only this visibly labeled test surface."""
    instruction = QLabel('无边框测试靶窗（不是游戏）\n点击“开始手动测试”，再点击测试按钮、输入小写 a、移动鼠标。\n覆盖层持续显示，倒计时结束后自动生成结果。')
    instruction.setWordWrap(True)
    target.layout().insertWidget(0, instruction)
    start = QPushButton('开始手动测试')
    target.layout().insertWidget(1, start)
    movement = MovementCounter()
    for widget in (target, button, editor):
        widget.setMouseTracking(True)
        widget.installEventFilter(movement)
    overlay = DanmakuOverlay({'enabled': False, 'opacity': 100, 'font_size': 30})
    state = {'started': False, 'finished': False, 'foreground_preserved_on_show': False, 'focus_lost_samples': 0}
    poll = QTimer()
    def observe_focus():
        if state['started'] and int(user.GetForegroundWindow() or 0) != int(target.winId()):
            state['focus_lost_samples'] += 1
    poll.timeout.connect(observe_focus)
    poll.start(100)
    def finish():
        if not state['started']:
            return
        state['finished'] = True
        poll.stop()
        report = {**state, 'mode': 'manual', 'game_test': False, 'input_injected': False,
                  'mouse_clicked_under_overlay': len(clicked) > 0,
                  'keyboard_received_under_overlay': editor.text().lower() == 'a',
                  'mouse_moves_received': movement.count, 'native_status': overlay.native_status}
        checks = (report['foreground_preserved_on_show'], report['mouse_clicked_under_overlay'],
                  report['keyboard_received_under_overlay'], movement.count > 0)
        report['status'] = 'PASS' if all(checks) and not report['focus_lost_samples'] else 'UNVERIFIED'
        state['result'] = report['status']
        write_report(report, True)
        overlay.close()
        target.close()
        app.quit()
    def begin():
        if int(user.GetForegroundWindow() or 0) != int(target.winId()):
            instruction.setText('请先将测试靶窗置于前台，然后再次点击开始。')
            return
        clicked.clear()
        movement.count = 0
        editor.clear()
        state['started'] = True
        start.setEnabled(False)
        overlay.apply_config({'enabled': True})
        overlay.add_comment('【手动验收】点击、输入 a、移动鼠标；这不是游戏验收')
        state['foreground_preserved_on_show'] = int(user.GetForegroundWindow() or 0) == int(target.winId())
        instruction.setText(f'正在测试：请点击按钮、输入 a 并移动鼠标；{seconds} 秒后自动结束。\n关闭此靶窗会取消测试，不会得出游戏兼容结论。')
        QTimer.singleShot(seconds * 1000, finish)
    start.clicked.connect(begin)
    app.exec()
    overlay.close()
    if not state['finished']:
        write_report({'status': 'UNVERIFIED', 'mode': 'manual', 'reason': '测试未开始或被提前关闭',
                      'input_injected': False, 'game_test': False}, True)
    return 0 if state.get('result') == 'PASS' else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manual', action='store_true', help='无输入注入的人工无边框测试')
    parser.add_argument('--seconds', type=int, default=20)
    args = parser.parse_args()
    if not 5 <= args.seconds <= 300:
        parser.error('--seconds 必须在5到300之间')
    if sys.platform != "win32":
        raise SystemExit("真实输入穿透探针需要 Windows")
    app = QApplication([])
    target = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    target.setWindowTitle("ShadowCommentator · 输入穿透自动验收靶窗")
    layout = QVBoxLayout(target)
    button = QPushButton("仅供本测试点击")
    editor = QLineEdit()
    layout.addWidget(button)
    layout.addWidget(editor)
    clicked = []
    button.clicked.connect(lambda: clicked.append(True))
    target.setGeometry(150, 150, 460, 200)
    target.show()
    target.activateWindow()
    editor.setFocus()
    QTest.qWait(300)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    user.SetForegroundWindow(int(target.winId()))
    target.activateWindow()
    editor.setFocus()
    QTest.qWait(200)
    before = int(user.GetForegroundWindow() or 0)
    if args.manual:
        return manual_probe(app, target, button, editor, clicked, user, args.seconds)
    if before != int(target.winId()):
        report = {"status": "UNVERIFIED", "reason": "测试无法取得前台焦点；不向其它窗口注入输入",
                  "target_hwnd": int(target.winId()), "foreground_hwnd": before}
        write_report(report)
        target.close()
        return 2
    overlay = DanmakuOverlay({"font_size": 30, "opacity": 100, "speed": 100,
                              "max_comments": 12, "monitor_index": 0, "enabled": True})
    overlay.show()
    overlay.add_comment("【模拟】真实 Windows 输入穿透测试")
    QTest.qWait(200)
    after = int(user.GetForegroundWindow() or 0)
    def focus_is_safe():
        return int(user.GetForegroundWindow() or 0) == int(target.winId())
    def abort_focus():
        write_report({'status': 'UNVERIFIED', 'reason': '测试期间丢失前台焦点，立即停止注入',
                      'game_test': False, 'target_hwnd': int(target.winId())})
        overlay.close()
        target.close()
        return 2
    if not focus_is_safe():
        return abort_focus()
    # The down/up pair is submitted together so a focus transition cannot leave a key held.
    class MouseInput(ctypes.Structure):
        _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('mouseData', wintypes.DWORD),
                    ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]
    class KeyInput(ctypes.Structure):
        _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', wintypes.DWORD),
                    ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]
    class InputUnion(ctypes.Union):
        _fields_ = [('mi', MouseInput), ('ki', KeyInput)]
    class Input(ctypes.Structure):
        _anonymous_ = ('data',)
        _fields_ = [('type', wintypes.DWORD), ('data', InputUnion)]
    user.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
    user.SendInput.restype = wintypes.UINT
    keys = (Input * 2)()
    keys[0].type = keys[1].type = 1
    keys[0].ki = KeyInput(0x41, 0, 0, 0, 0)
    keys[1].ki = KeyInput(0x41, 0, 2, 0, 0)
    if not focus_is_safe():
        return abort_focus()
    sent_keys = int(user.SendInput(2, keys, ctypes.sizeof(Input)))
    QTest.qWait(120)
    text = editor.text()
    old_point = wintypes.POINT()
    user.GetCursorPos(ctypes.byref(old_point))
    center = button.mapToGlobal(button.rect().center())
    try:
        if not focus_is_safe():
            return abort_focus()
        user.SetCursorPos(center.x(), center.y())
        clicks = (Input * 2)()
        clicks[0].mi = MouseInput(0, 0, 0, 2, 0, 0)
        clicks[1].mi = MouseInput(0, 0, 0, 4, 0, 0)
        if not focus_is_safe():
            return abort_focus()
        sent_clicks = int(user.SendInput(2, clicks, ctypes.sizeof(Input)))
        QTest.qWait(200)
    finally:
        if focus_is_safe():
            user.SetCursorPos(old_point.x, old_point.y)
    report = {"foreground_preserved": before == after == int(target.winId()),
              "keyboard_received_under_overlay": text.lower() == "a",
              "mouse_clicked_under_overlay": bool(clicked),
              "target_hwnd": int(target.winId()), "before": before, "after": after,
              'key_inputs_sent': sent_keys, 'mouse_inputs_sent': sent_clicks,
              'game_test': False, 'mode': 'automatic'}
    report['status'] = 'PASS' if all(report[key] for key in ('foreground_preserved', 'keyboard_received_under_overlay', 'mouse_clicked_under_overlay')) else 'FAIL'
    write_report(report)
    overlay.close()
    target.close()
    app.processEvents()
    return 0 if all(report[key] for key in ("foreground_preserved", "keyboard_received_under_overlay", "mouse_clicked_under_overlay")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
