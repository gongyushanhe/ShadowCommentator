"""Pluggable WGC window capture with a guarded visible-desktop MSS fallback."""
from abc import ABC, abstractmethod
import ctypes
from ctypes import wintypes
import logging
import sys
import threading
import time
import cv2
import numpy as np
from ..config import AppConfig
from ..contracts import Frame, WindowInfo
from .wgc import AutoCaptureProvider, CaptureSafetyError, FrameUnavailable, WGCCaptureProvider


def capture_capabilities() -> dict:
    import importlib.util
    build = sys.getwindowsversion().build if sys.platform == 'win32' else 0
    return {'windows_build': build, 'wgc_os_eligible': build >= 18362,
            'wgc_runtime_verified': False, 'wgc_implemented': True,
            'wgc_package_installed': importlib.util.find_spec('windows_capture') is not None,
            'provider': 'WGC 精确窗口优先，MSS 安全回退',
            'capture_exclusion_os_eligible': build >= 19041,
            'note': 'WGC 窗口 API 要求 Win10 1903+；运行时由原生 IsSupported 和首帧验证。MSS/显示器捕获必须先验证弹幕排除。'}


def _user32():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.IsWindow.argtypes = [wintypes.HWND]
    user.IsWindow.restype = wintypes.BOOL
    user.IsIconic.argtypes = [wintypes.HWND]
    user.IsIconic.restype = wintypes.BOOL
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetClientRect.restype = wintypes.BOOL
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.ClientToScreen.restype = wintypes.BOOL
    return user


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    if sys.platform != 'win32':
        raise RuntimeError('窗口捕获仅支持 Windows')
    user = _user32()
    if not user.IsWindow(hwnd) or user.IsIconic(hwnd):
        raise RuntimeError('目标窗口已关闭或最小化；请恢复游戏窗口')
    rect, point = wintypes.RECT(), wintypes.POINT(0, 0)
    if not user.GetClientRect(hwnd, ctypes.byref(rect)) or not user.ClientToScreen(hwnd, ctypes.byref(point)):
        raise RuntimeError('无法取得目标窗口区域')
    width, height = rect.right-rect.left, rect.bottom-rect.top
    if width < 2 or height < 2:
        raise RuntimeError('目标窗口区域为空')
    return point.x, point.y, width, height


def enumerate_windows() -> list[WindowInfo]:
    if sys.platform != 'win32':
        return []
    import os
    user = _user32()
    user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    results = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    @callback_type
    def callback(hwnd, _):
        if not user.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == os.getpid():
            return True
        size = user.GetWindowTextLengthW(hwnd)
        if size:
            buf = ctypes.create_unicode_buffer(size+1)
            user.GetWindowTextW(hwnd, buf, size+1)
            try:
                results.append(WindowInfo(int(hwnd), buf.value, window_rect(hwnd)))
            except RuntimeError:
                pass
        return True
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.EnumWindows(callback, 0)
    return sorted(results, key=lambda x: x.title.casefold())


class CaptureProvider(ABC):
    @abstractmethod
    def grab(self) -> np.ndarray: ...
    @abstractmethod
    def close(self) -> None: ...


class MSSCaptureProvider(CaptureProvider):
    def __init__(self, config: AppConfig):
        if config.remote_streaming or not config.capture_exclusion_verified:
            raise CaptureSafetyError('弹幕排除未验证，禁止 MSS 可见桌面捕获以防循环识别；请选择 WGC 游戏窗口')
        import mss
        self.config = config
        self.name = 'mss-visible-region'
        self.warning = 'MSS 可见区域捕获：目标被遮挡会影响画面'
        self.diagnostics = {'provider': self.name, 'capture_exclusion_verified': True}
        self.sct = mss.mss()

    def grab(self):
        if self.config.target_hwnd:
            x, y, w, h = window_rect(self.config.target_hwnd)
            region = {'left': x, 'top': y, 'width': w, 'height': h}
        else:
            idx = self.config.monitor_index+1
            if idx >= len(self.sct.monitors):
                raise RuntimeError('所选显示器已断开；请重新选择')
            region = dict(self.sct.monitors[idx])
        if self.config.roi:
            x, y, w, h = self.config.roi
            region = {'left': region['left']+round(region['width']*x),
                      'top': region['top']+round(region['height']*y),
                      'width': max(1, round(region['width']*w)),
                      'height': max(1, round(region['height']*h))}
        image = np.asarray(self.sct.grab(region))[:, :, :3].copy()
        height, width = image.shape[:2]
        scale = min(self.config.input_width/width, self.config.input_height/height, 1)
        if scale < 1:
            image = cv2.resize(image, (max(1, round(width*scale)), max(1, round(height*scale))), interpolation=cv2.INTER_AREA)
        return image

    def close(self):
        self.sct.close()


class CaptureManager:
    def __init__(self, config: AppConfig, provider_factory=None):
        self.config = config.model_copy(deep=True)
        self.provider_factory = provider_factory or self._production_provider
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread = None
        self._slot = None
        self._fps = 2.0
        self.dropped = 0
        self.unchanged = 0
        self.capture_ms = 0.0
        self.error = ''
        self.running = False
        self.backend = ''
        self.warning = ''
        self.diagnostics = {}

    @staticmethod
    def _production_provider(config):
        if config.remote_streaming:
            # Streaming must see our overlay, so desktop capture cannot exclude it.
            # Preserve the existing WGC-window path and fail-closed fallback guards.
            config = config.model_copy(update={'capture_exclusion_verified': False})
        backend = config.capture_backend
        if backend == 'mss':
            return MSSCaptureProvider(config)
        if backend == 'wgc':
            return WGCCaptureProvider(config)
        return AutoCaptureProvider(config)

    @property
    def status(self):
        if not self.running:
            return self.error or '已停止采集'
        return self.error or f'{self.backend or "正在初始化捕获"} 捕获中'

    def set_fps(self, fps: float):
        self._fps = max(0.2, min(10, float(fps)))

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._slot = None
            self.running = True
            self._thread = threading.Thread(target=self._run, name='capture', daemon=True)
            self._thread.start()

    def stop(self):
        # Serialize with the actual acquisition: after this returns, no grab can begin.
        self._stop.set()
        with self._lock:
            self.running = False
            self._slot = None
        if self._thread and threading.current_thread() is not self._thread:
            self._thread.join(timeout=3)
        if self._thread and self._thread.is_alive():
            self.error = '捕获线程未及时退出；禁止重复启动'

    def latest(self) -> Frame | None:
        with self._lock:
            frame, self._slot = self._slot, None
            if not self.running:
                return None
            return frame

    def _run(self):
        provider = None
        previous = None
        sequence = 0
        last_emitted = 0.0
        try:
            while not self._stop.is_set():
                began = time.monotonic()
                try:
                    with self._lock:
                        if self._stop.is_set():
                            break
                        if provider is None:
                            provider = self.provider_factory(self.config)
                        if hasattr(provider, 'set_fps'):
                            provider.set_fps(self._fps)
                        image = provider.grab()
                    self.backend = getattr(provider, 'name', 'custom-provider')
                    self.warning = getattr(provider, 'warning', '')
                    self.diagnostics = getattr(provider, 'diagnostics', {})
                    self.capture_ms = getattr(provider, 'processing_ms', None) or (time.monotonic()-began)*1000
                    thumb = cv2.cvtColor(cv2.resize(image, (64, 36)), cv2.COLOR_BGR2GRAY)
                    delta = 255 if previous is None else float(np.mean(cv2.absdiff(previous, thumb)))
                    previous = thumb
                    self.error = ''
                    now = time.monotonic()
                    # A periodic evidence frame enables cross-frame checks on a stationary death/menu screen.
                    if delta < 1.5 and now-last_emitted < 2:
                        self.unchanged += 1
                    else:
                        sequence += 1
                        frame = Frame(image, getattr(provider, 'captured_at', None) or now, sequence, self.backend)
                        with self._lock:
                            if not self._stop.is_set():
                                self.dropped += int(self._slot is not None)
                                self._slot = frame
                                last_emitted = now
                except FrameUnavailable as exc:
                    self.error = str(exc)
                    if provider:
                        self.backend = getattr(provider, 'name', '')
                        self.diagnostics = getattr(provider, 'diagnostics', {})
                except CaptureSafetyError as exc:
                    self.error = str(exc)
                    logging.warning('捕获安全保护: %s', exc)
                    self._stop.set()
                except Exception as exc:
                    self.error = str(exc)
                    logging.warning('捕获失败: %s', exc)
                    if provider:
                        try:
                            provider.close()
                        except Exception:
                            pass
                        provider = None
                    self._stop.wait(1)
                self._stop.wait(max(0, 1/self._fps-(time.monotonic()-began)))
        finally:
            if provider:
                try:
                    provider.close()
                except Exception:
                    logging.exception('关闭捕获 provider 失败')
            with self._lock:
                self.running = False
                self._slot = None
