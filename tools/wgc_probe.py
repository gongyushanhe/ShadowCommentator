"""Real WGC validation using only this process's synthetic Windows test targets."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget
import numpy as np
from shadowcommentator.capture import CaptureManager, capture_capabilities
from shadowcommentator.capture.manager import window_rect
from shadowcommentator.config import AppConfig


class Target(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle('ShadowCommentator WGC synthetic target — not a game')
        self.tick = 0

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#20d040'))
        painter.fillRect(0, 0, 30 + self.tick % 120, 30, QColor('white'))
        painter.setPen(QColor('black'))
        painter.drawText(40, 70, f'WGC TEST TARGET {self.tick}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('artifacts/wgc-probe.json'))
    args = parser.parse_args()
    report = {'capabilities': capture_capabilities(), 'input': 'own synthetic Qt window only',
              'images_saved': False, 'frames': [], 'stage_changes': [],
              'discarded_pre_stage_frames': 0,
              'minimized_checks_after_settle': 0, 'minimized_frames_after_settle': 0,
              'started_utc': datetime.now(timezone.utc).isoformat()}
    if sys.platform != 'win32':
        report['error'] = 'Windows required'
        return 2
    app = QApplication([])
    target = Target()
    target.setGeometry(120, 120, 480, 300)
    target.show()
    cover = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    cover.setWindowTitle('ShadowCommentator WGC occluder — own test only')
    cover.setStyleSheet('background: #2030e0;')
    cover.setGeometry(target.geometry())
    manager = CaptureManager(AppConfig(target_hwnd=int(target.winId()), capture_backend='wgc'))
    manager.set_fps(5)
    began = time.monotonic()
    current = {'stage': 'initial', 'started': False, 'changed_at': began,
               'expected_shape': [300, 480, 3]}
    import mss
    visible_capture = mss.MSS()

    def change_stage(name):
        current['stage'] = name
        current['changed_at'] = time.monotonic()
        if name != 'minimized':
            _, _, width, height = window_rect(int(target.winId()))
            scale = min(1., 960 / width, 540 / height)
            current['expected_shape'] = [round(height * scale), round(width * scale), 3]
        report['stage_changes'].append({'stage': name,
            'changed_at': current['changed_at'],
            'seconds_since_start': round(current['changed_at'] - began, 3),
            'expected_shape': list(current['expected_shape'])})

    def occluder_pixel():
        # A 16x16 sample wholly inside our blue test window proves actual desktop occlusion.
        # No whole-screen capture, foreign window content, or persistent image is needed.
        x, y, width, height = window_rect(int(cover.winId()))
        sample = np.asarray(visible_capture.grab({'left': x + width // 2 - 8,
            'top': y + height // 2 - 8, 'width': 16, 'height': 16}))[:, :, :3]
        median = np.median(sample.reshape(-1, 3), axis=0).tolist()
        return {'region': [x + width // 2 - 8, y + height // 2 - 8, 16, 16],
                'median_bgr': median,
                'blue_visible': median[0] > 150 and median[1] < 100 and median[2] < 100}

    change_stage('initial')

    def poll():
        elapsed = time.monotonic() - began
        target.tick += 1
        target.update()
        if not current['started'] and elapsed >= .4:
            manager.start()
            current['started'] = True
        if elapsed > 3 and current['stage'] == 'initial':
            cover.show()
            change_stage('occluded')
        if elapsed > 6 and current['stage'] == 'occluded':
            target.resize(640, 380)
            cover.setGeometry(target.geometry())
            change_stage('resized')
        if elapsed > 9 and current['stage'] == 'resized':
            target.showMinimized()
            change_stage('minimized')
        if elapsed > 11 and current['stage'] == 'minimized':
            target.showNormal()
            change_stage('restored')
        frame = manager.latest()
        stage_settled = time.monotonic() > current['changed_at'] + .2
        if current['stage'] == 'minimized' and stage_settled:
            report['minimized_checks_after_settle'] += 1
            report['minimized_frames_after_settle'] += int(frame is not None)
        if frame is not None and frame.captured_at <= current['changed_at'] + .2:
            # Never label a queued pre-transition frame with a newer stage name.
            report['discarded_pre_stage_frames'] += 1
            frame = None
        if frame is not None:
            # Green target vs blue occluder is robust without persisting captured content.
            mean_bgr = np.median(frame.image.reshape(-1, 3), axis=0).tolist()
            record = {'stage': current['stage'], 'shape': list(frame.image.shape),
                                     'source': frame.source, 'sequence': frame.sequence,
                                     'captured_at': frame.captured_at,
                                     'stage_changed_at': current['changed_at'],
                                     'seconds_after_stage_change': round(frame.captured_at - current['changed_at'], 3),
                                     'dimensions_match_stage': list(frame.image.shape) == current['expected_shape'],
                                     'age_seconds': round(time.monotonic() - frame.captured_at, 3),
                                     'median_bgr': mean_bgr,
                                     'green_target': mean_bgr[1] > 150 and mean_bgr[0] < 100}
            if current['stage'] in ('occluded', 'resized', 'restored'):
                try:
                    record['visible_desktop_occluder'] = occluder_pixel()
                except Exception as exc:
                    record['occluder_sampling_error'] = str(exc)
            report['frames'].append(record)
        if elapsed > 14:
            timer.stop()
            stop_began = time.monotonic()
            manager.stop()
            report.update(backend=manager.backend, diagnostics=manager.diagnostics,
                          error=manager.error, stop_seconds=round(time.monotonic() - stop_began, 3),
                          running_after_stop=manager.running, latest_after_stop=manager.latest() is not None)
            target.close()
            cover.close()
            app.quit()

    timer = QTimer()
    timer.timeout.connect(poll)
    timer.start(100)
    app.exec()
    visible_capture.close()
    frames = report['frames']
    report['wgc_succeeded'] = any(x['source'] == 'wgc-window' for x in frames)
    report['occlusion_isolation_passed'] = any(x['stage'] == 'occluded' and x['green_target']
        and x.get('visible_desktop_occluder', {}).get('blue_visible', False) for x in frames)
    report['resize_passed'] = any(x['stage'] == 'resized' and x['dimensions_match_stage'] for x in frames)
    report['minimize_passed'] = report['minimized_checks_after_settle'] >= 3 and report['minimized_frames_after_settle'] == 0
    report['restore_passed'] = any(x['stage'] == 'restored' and x['green_target']
        and x['dimensions_match_stage'] for x in frames)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'frames'}, ensure_ascii=False))
    return 0 if all(report[key] for key in ('wgc_succeeded', 'occlusion_isolation_passed',
        'resize_passed', 'minimize_passed', 'restore_passed')) else 1


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
