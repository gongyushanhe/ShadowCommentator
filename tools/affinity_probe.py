"""Validate affinity against pixels of our own test windows; never persist screen images."""
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mss
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from shadowcommentator.overlay.window import DanmakuOverlay
from shadowcommentator.overlay import native


class Target(QWidget):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(40, 160, 40))


class ProbeOverlay(DanmakuOverlay):
    marker = QRect()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.fillRect(self.marker, QColor(240, 0, 0))


def client_region(widget):
    user = native.user_api()
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    rect, point = wintypes.RECT(), wintypes.POINT()
    user.GetClientRect(int(widget.winId()), ctypes.byref(rect))
    user.ClientToScreen(int(widget.winId()), ctypes.byref(point))
    return {'left': point.x, 'top': point.y, 'width': rect.right, 'height': rect.bottom}


def main():
    if sys.platform != 'win32':
        raise SystemExit('Windows required')
    app = QApplication([])
    target = Target(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    target.setWindowTitle('ShadowCommentator affinity test target')
    screen = app.primaryScreen().geometry()
    target.setGeometry(screen.x()+150, screen.y()+140, 600, 350)
    target.show()
    QTest.qWait(300)
    target.raise_()
    QTest.qWait(100)
    region = client_region(target)
    with mss.mss() as sct:
        baseline = np.asarray(sct.grab(region))[:, :, :3].copy()
        green = lambda image: float(np.mean((image[:, :, 1] > 120) & (image[:, :, 0] < 80) & (image[:, :, 2] < 80)))
        report = {'target_region': region, 'baseline_green_fraction': green(baseline),
                  'screen_images_persisted': False, 'game_test': False}
        overlay = ProbeOverlay({'enabled': True, 'opacity': 100})
        global_point = target.mapToGlobal(QPoint(100, 100))
        local = global_point - overlay.pos()
        overlay.marker = QRect(local.x(), local.y(), 100, 100)
        overlay.update()
        QTest.qWait(300)
        report['native_status'] = overlay.native_status
        report['none'] = native.affinity(int(overlay.winId()), 0)
        overlay.update()
        QTest.qWait(200)
        visible = np.asarray(sct.grab(region))[:, :, :3].copy()
        report['exclude'] = native.affinity(int(overlay.winId()), 0x11)
        QTest.qWait(200)
        excluded = np.asarray(sct.grab(region))[:, :, :3].copy()
        red = lambda image: int(np.sum((image[:, :, 2] > 200) & (image[:, :, 1] < 80) & (image[:, :, 0] < 80)))
        report['none_red_pixels'] = red(visible)
        report['excluded_red_pixels'] = red(excluded)
        report['none_green_fraction'] = green(visible)
        report['excluded_green_fraction'] = green(excluded)
        report['background_transparent'] = report['none_green_fraction'] > .9
        red_mask = (visible[:, :, 2] > 200) & (visible[:, :, 1] < 80) & (visible[:, :, 0] < 80)
        overlay.apply_config({'opacity': 50})
        QTest.qWait(100)
        native.affinity(int(overlay.winId()), 0)
        QTest.qWait(150)
        half = np.asarray(sct.grab(region))[:, :, :3].copy()
        if np.sum(red_mask) > 2500:
            actual = np.mean(half[red_mask], axis=0)
            expected = np.mean((visible[red_mask].astype(float)+baseline[red_mask])/2, axis=0)
            report['half_opacity_mean_bgr'] = [round(float(v), 2) for v in actual]
            report['half_opacity_expected_bgr'] = [round(float(v), 2) for v in expected]
            report['half_opacity_verified'] = bool(np.max(np.abs(actual-expected)) < 5)
        else:
            report['half_opacity_verified'] = False
        overlay.apply_config({'opacity': 100})
        report['pixel_verified'] = bool(report['baseline_green_fraction'] > .98
            and report['none_red_pixels'] > 2500 and report['excluded_red_pixels'] < 10
            and report['excluded_green_fraction'] > .98 and report['exclude']['api_confirmed']
            and report['background_transparent'] and report['half_opacity_verified'])
        report['status'] = 'PASS' if report['pixel_verified'] else 'UNVERIFIED'
        if not report['pixel_verified']:
            report['reason'] = 'Pixel marker or target not reliably visible; no exclusion success claim'
        overlay.close()
    target.close()
    app.processEvents()
    output = Path('artifacts/affinity-v2.json')
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items() if key != 'native_status'}, ensure_ascii=False))
    return 0 if report['pixel_verified'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
