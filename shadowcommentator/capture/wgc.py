"""Exact-HWND Windows Graphics Capture isolated from GUI/native driver stalls.

windows-capture 2.0.1 performs CreateForWindow and IsSupported in its Rust core.
Only the latest resized BGR frame crosses a fixed-size shared-memory slot.
"""
from __future__ import annotations

import importlib.metadata
import logging
import multiprocessing as mp
import queue
import sys
import time

import cv2
import numpy as np


class FrameUnavailable(RuntimeError):
    """No *new* native frame yet; preserve the active provider, do not duplicate it."""


class CaptureSafetyError(RuntimeError):
    """An unsafe desktop fallback must fail closed instead of observing our overlay."""


def _publish_status(messages, kind, **details):
    try:
        messages.put_nowait({'kind': kind, **details})
    except queue.Full:
        pass


def _wgc_worker(settings, storage, metadata, lock, changed, stopped, messages, fps):
    """Spawn target. No GUI, network, permanent images, or application injection."""
    capture = control = None
    try:
        from windows_capture import WindowsCapture
        kwargs = {'cursor_capture': None, 'draw_border': None,
                  'monitor_index': None, 'window_hwnd': settings['target_hwnd'] or None}
        if not settings['target_hwnd']:
            kwargs['monitor_index'] = settings['monitor_index'] + 1
        # Do not request Win11-only optional session properties on Windows 10.
        capture = WindowsCapture(**kwargs)
        last_published = float('-inf')

        @capture.event
        def on_frame_arrived(frame, internal_control):
            nonlocal last_published
            if stopped.is_set():
                internal_control.stop()
                return
            now = time.monotonic()
            if now - last_published < 1 / max(.2, min(10., fps.value)):
                return
            began = time.perf_counter()
            image = frame.frame_buffer[:, :, :3]
            if settings['roi']:
                x, y, w, h = settings['roi']
                height, width = image.shape[:2]
                left, top = round(x * width), round(y * height)
                image = image[top:max(top + 1, round((y + h) * height)),
                              left:max(left + 1, round((x + w) * width))]
            height, width = image.shape[:2]
            scale = min(1., settings['input_width'] / width, settings['input_height'] / height)
            if scale < 1:
                image = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
            image = np.ascontiguousarray(image)
            height, width = image.shape[:2]
            with lock:
                if stopped.is_set():
                    internal_control.stop()
                    return
                view = np.frombuffer(storage, dtype=np.uint8, count=image.size)
                view[:] = image.reshape(-1)
                metadata[0] += 1
                metadata[1:5] = [now, width, height, (time.perf_counter() - began) * 1000]
                last_published = now
                changed.set()

        @capture.event
        def on_closed():
            _publish_status(messages, 'closed', message='WGC 目标窗口或捕获会话已关闭')
            stopped.set()
            changed.set()

        control = capture.start_free_threaded()
        _publish_status(messages, 'ready', is_supported=True,
                        package=importlib.metadata.version('windows-capture'))
        while not stopped.wait(.05):
            if control.is_finished():
                _publish_status(messages, 'closed', message='WGC 原生捕获线程已结束')
                break
        if control is not None:
            control.stop()
    except BaseException as exc:
        _publish_status(messages, 'error', message=f'{type(exc).__name__}: {exc}')
    finally:
        changed.set()


class WGCCaptureProvider:
    """Same grab/close interface as MSS; a new-frame timeout is not a screenshot."""
    def __init__(self, config):
        if sys.platform != 'win32' or sys.getwindowsversion().build < 18362:
            raise RuntimeError('WGC CreateForWindow 需要 Windows 10 build 18362 或更高')
        if not config.target_hwnd and not config.capture_exclusion_verified:
            raise CaptureSafetyError('弹幕排除未验证，禁止捕获整个显示器；请选择具体游戏窗口')
        # Validate the *published wheel*, not an API observed only on the main branch.
        import inspect
        from windows_capture import WindowsCapture
        if 'window_hwnd' not in inspect.signature(WindowsCapture).parameters:
            raise RuntimeError('当前 windows-capture 不支持精确 HWND，请安装项目锁定版本')
        if config.target_hwnd:
            from .manager import window_rect
            window_rect(config.target_hwnd)
        self.config = config.model_copy(deep=True)
        self.name = 'wgc-window' if config.target_hwnd else 'wgc-monitor'
        self.warning = ''
        self.diagnostics = {'provider': self.name, 'target_hwnd': config.target_hwnd,
                            'windows_build': sys.getwindowsversion().build,
                            'wgc_runtime_verified': False, 'session_ready': False,
                            'first_frame_received': False, 'process_isolated': True}
        self.captured_at = None
        self.processing_ms = None
        self._context = mp.get_context('spawn')
        self._storage = self._context.RawArray('B', config.input_width * config.input_height * 3)
        self._metadata = self._context.RawArray('d', 5)
        self._lock = self._context.Lock()
        self._changed, self._stopped = self._context.Event(), self._context.Event()
        self._messages = self._context.Queue(maxsize=8)
        self._fps = self._context.RawValue('d', 2.)
        self._sequence = 0
        self._error = ''
        self._closed = False
        self._deadline = time.monotonic() + 8
        settings = {key: getattr(config, key) for key in ('target_hwnd', 'monitor_index', 'input_width', 'input_height', 'roi')}
        self._process = self._context.Process(target=_wgc_worker,
            args=(settings, self._storage, self._metadata, self._lock, self._changed,
                  self._stopped, self._messages, self._fps), name='wgc-native', daemon=True)
        self._process.start()

    def set_fps(self, fps):
        self._fps.value = max(.2, min(10., float(fps)))

    def _read_status(self):
        while True:
            try:
                message = self._messages.get_nowait()
            except queue.Empty:
                break
            if message['kind'] == 'ready':
                self.diagnostics.update(session_ready=True, is_supported=True,
                                        package=message['package'])
            else:
                self._error = message.get('message', message['kind'])
                self.diagnostics['error'] = self._error

    def grab(self):
        if self._closed:
            raise RuntimeError('WGC provider 已关闭')
        if self.config.target_hwnd:
            from .manager import window_rect
            window_rect(self.config.target_hwnd)
        self._changed.wait(.15)
        self._read_status()
        if self._error:
            raise RuntimeError(self._error)
        if not self._process.is_alive():
            raise RuntimeError(f'WGC 子进程退出，exitcode={self._process.exitcode}')
        if not self._lock.acquire(timeout=.05):
            raise FrameUnavailable('WGC 共享槽暂忙，等待下一帧')
        try:
            sequence = int(self._metadata[0])
            if sequence != self._sequence:
                captured_at, width, height, self.processing_ms = self._metadata[1:5]
                width, height = int(width), int(height)
                image = np.frombuffer(self._storage, dtype=np.uint8, count=width * height * 3).reshape(height, width, 3).copy()
                self._sequence, self.captured_at = sequence, captured_at
                self._changed.clear()
                if time.monotonic() - captured_at > self.config.frame_max_age:
                    raise FrameUnavailable('WGC 帧已过期，等待新画面')
                self.diagnostics.update(first_frame_received=True, wgc_runtime_verified=True)
                return image
            self._changed.clear()
        finally:
            self._lock.release()
        if time.monotonic() > self._deadline and not self.diagnostics.get('first_frame_received', False):
            raise TimeoutError('WGC 原生初始化或等待首帧超过 8 秒')
        raise FrameUnavailable('等待 WGC 新画面；未把旧帧重复作为新截图')

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stopped.set()
        self._changed.set()
        # Drivers/native code can stall: the GUI never waits indefinitely for them.
        self._process.join(timeout=.35)
        if self._process.is_alive():
            self._process.terminate()
            self._process.join(timeout=.35)
            self.diagnostics['terminated_after_stop_timeout'] = True
        self._messages.close()
        self._messages.cancel_join_thread()


class AutoCaptureProvider:
    def __init__(self, config):
        self.config = config
        self.warning = ''
        self._failed_wgc = None
        self._provider = None
        try:
            self._provider = WGCCaptureProvider(config)
        except CaptureSafetyError:
            raise
        except Exception as exc:
            self._fallback(exc)

    @property
    def name(self):
        return self._provider.name

    @property
    def diagnostics(self):
        return {**getattr(self._provider, 'diagnostics', {}), 'wgc_failure': self._failed_wgc}

    @property
    def captured_at(self):
        return getattr(self._provider, 'captured_at', None)

    @property
    def processing_ms(self):
        return getattr(self._provider, 'processing_ms', None)

    def set_fps(self, fps):
        if hasattr(self._provider, 'set_fps'):
            self._provider.set_fps(fps)

    def _fallback(self, exc):
        self._failed_wgc = str(exc)
        logging.warning('WGC 捕获失败，评估安全回退: %s', exc)
        if self._provider:
            self._provider.close()
        if not self.config.capture_exclusion_verified:
            raise CaptureSafetyError(f'WGC 不可用：{exc}；弹幕排除未验证，已阻断不安全的 MSS 回退。请选择可捕获的游戏窗口。') from exc
        from .manager import MSSCaptureProvider
        self._provider = MSSCaptureProvider(self.config)
        self.warning = f'WGC 不可用：{exc}；已安全回退 MSS 可见区域（遮挡会影响画面）'
        logging.warning('%s', self.warning)

    def grab(self):
        try:
            return self._provider.grab()
        except FrameUnavailable:
            raise
        except Exception as exc:
            if self._provider.name.startswith('wgc'):
                self._fallback(exc)
                return self._provider.grab()
            raise

    def close(self):
        if self._provider:
            self._provider.close()
