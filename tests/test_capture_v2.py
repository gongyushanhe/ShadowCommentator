"""Backend selection, native-frame freshness and stop/error boundary regressions."""
import queue
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from shadowcommentator.capture import CaptureManager, CaptureSafetyError, FrameUnavailable, WGCCaptureProvider
from shadowcommentator.capture.manager import MSSCaptureProvider, capture_capabilities
from shadowcommentator.capture.wgc import AutoCaptureProvider
from shadowcommentator.config import AppConfig


def wait_until(predicate, seconds=2):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.01)
    assert predicate()


def test_unsafe_visible_desktop_and_monitor_capture_fail_closed():
    config = AppConfig(capture_exclusion_verified=False)
    with pytest.raises(CaptureSafetyError, match='循环识别'):
        MSSCaptureProvider(config)
    with pytest.raises(CaptureSafetyError, match='整个显示器'):
        WGCCaptureProvider(config)


def test_mss_fallback_requires_verified_exclusion(monkeypatch):
    class BrokenWGC:
        def __init__(self, config):
            raise RuntimeError('native IsSupported false')

    monkeypatch.setattr('shadowcommentator.capture.wgc.WGCCaptureProvider', BrokenWGC)
    with pytest.raises(CaptureSafetyError, match='已阻断'):
        AutoCaptureProvider(AppConfig(target_hwnd=123))


def test_safe_fallback_exposes_true_source_and_failure(monkeypatch):
    class BrokenWGC:
        name = 'wgc-window'
        closed = False
        def __init__(self, config): pass
        def grab(self): raise RuntimeError('native failed')
        def close(self): self.closed = True

    class FakeMSS:
        name = 'mss-visible-region'
        diagnostics = {'safe_test_fallback': True}
        def __init__(self, config): pass
        def grab(self): return np.zeros((10, 10, 3), dtype=np.uint8)
        def close(self): pass

    monkeypatch.setattr('shadowcommentator.capture.wgc.WGCCaptureProvider', BrokenWGC)
    monkeypatch.setattr('shadowcommentator.capture.manager.MSSCaptureProvider', FakeMSS)
    provider = AutoCaptureProvider(AppConfig(target_hwnd=123, capture_exclusion_verified=True))
    assert provider.grab().shape == (10, 10, 3)
    assert provider.name == 'mss-visible-region'
    assert provider.diagnostics['wgc_failure'] == 'native failed'
    assert '回退' in provider.warning
    provider.close()


def test_pending_native_frame_is_not_recreated_or_published():
    class PendingProvider:
        count = 0
        closed = 0
        name = 'wgc-window'
        def __init__(self, config): PendingProvider.count += 1
        def grab(self): raise FrameUnavailable('no new frame')
        def close(self): PendingProvider.closed += 1

    manager = CaptureManager(AppConfig(), PendingProvider)
    manager.set_fps(10)
    manager.start()
    wait_until(lambda: bool(manager.error))
    time.sleep(.2)
    assert manager.latest() is None
    assert manager.running
    assert PendingProvider.count == 1
    manager.stop()
    assert PendingProvider.closed == 1
    assert not manager.running


def test_safety_error_stops_without_repeated_acquisition():
    class UnsafeProvider:
        count = 0
        def __init__(self, config): UnsafeProvider.count += 1
        def grab(self): raise CaptureSafetyError('unverified overlay')
        def close(self): pass

    manager = CaptureManager(AppConfig(), UnsafeProvider)
    manager.start()
    wait_until(lambda: not manager.running)
    assert UnsafeProvider.count == 1
    assert manager.latest() is None
    assert 'unverified' in manager.error


def test_frame_source_and_native_capture_timestamp_are_preserved():
    class NativeProvider:
        name = 'wgc-window'
        captured_at = time.monotonic() - .2
        processing_ms = 3.5
        def __init__(self, config): pass
        def grab(self): return np.zeros((32, 32, 3), np.uint8)
        def close(self): pass

    manager = CaptureManager(AppConfig(), NativeProvider)
    manager.start()
    wait_until(lambda: manager._slot is not None)
    frame = manager.latest()
    manager.stop()
    assert frame.source == 'wgc-window'
    assert frame.captured_at == NativeProvider.captured_at
    assert manager.capture_ms == 3.5


def test_unsupported_os_rejected_before_native_constructor(monkeypatch):
    monkeypatch.setattr('shadowcommentator.capture.wgc.sys.getwindowsversion',
                        lambda: SimpleNamespace(build=17763))
    with pytest.raises(RuntimeError, match='18362'):
        WGCCaptureProvider(AppConfig(target_hwnd=123))


def test_native_timeout_does_not_relabel_old_shared_frame(monkeypatch):
    provider = WGCCaptureProvider.__new__(WGCCaptureProvider)
    provider._closed = False
    provider.config = AppConfig()
    provider._changed = threading.Event()
    provider._lock = threading.Lock()
    provider._metadata = [1, time.monotonic() - 60, 2, 2, 1]
    provider._storage = bytearray(12)
    provider._sequence = 0
    provider._error = ''
    provider._process = SimpleNamespace(is_alive=lambda: True)
    provider._messages = queue.Queue()
    provider._deadline = time.monotonic() + 1
    provider.diagnostics = {'wgc_runtime_verified': True}
    with pytest.raises(FrameUnavailable, match='过期'):
        provider.grab()
    # A second read of that *same* native sequence cannot produce a fresh frame.
    with pytest.raises(FrameUnavailable, match='旧帧'):
        provider.grab()


def test_native_handshake_timeout_is_bounded():
    provider = WGCCaptureProvider.__new__(WGCCaptureProvider)
    provider._closed = False
    provider.config = AppConfig()
    provider._changed = threading.Event()
    provider._lock = threading.Lock()
    provider._metadata = [0, 0, 0, 0, 0]
    provider._sequence = 0
    provider._error = ''
    provider._process = SimpleNamespace(is_alive=lambda: True)
    provider._messages = queue.Queue()
    provider._deadline = time.monotonic() - 1
    provider.diagnostics = {'wgc_runtime_verified': False}
    began = time.monotonic()
    with pytest.raises(TimeoutError, match='8 秒'):
        provider.grab()
    assert time.monotonic() - began < .5


def test_ready_without_first_frame_also_times_out():
    provider = WGCCaptureProvider.__new__(WGCCaptureProvider)
    provider._closed = False
    provider.config = AppConfig()
    provider._changed = threading.Event()
    provider._lock = threading.Lock()
    provider._metadata = [0, 0, 0, 0, 0]
    provider._sequence = 0
    provider._error = ''
    provider._process = SimpleNamespace(is_alive=lambda: True)
    provider._messages = queue.Queue()
    provider._deadline = time.monotonic() - 1
    provider.diagnostics = {'session_ready': True, 'is_supported': True,
                            'wgc_runtime_verified': False, 'first_frame_received': False}
    with pytest.raises(TimeoutError, match='首帧'):
        provider.grab()


def test_window_lost_error_clears_provider_and_recovers():
    class RecoveringProvider:
        made = 0
        def __init__(self, config):
            RecoveringProvider.made += 1
            self.failure = RecoveringProvider.made == 1
        def grab(self):
            if self.failure:
                raise RuntimeError('target minimized')
            return np.zeros((10, 10, 3), np.uint8)
        def close(self): pass

    manager = CaptureManager(AppConfig(), RecoveringProvider)
    manager.start()
    wait_until(lambda: RecoveringProvider.made > 1, seconds=2.5)
    wait_until(lambda: manager._slot is not None)
    assert manager.error == ''
    manager.stop()


def test_stop_during_native_wait_prevents_any_published_frame():
    entered = threading.Event()
    class SlowProvider:
        acquired = 0
        def __init__(self, config): pass
        def grab(self):
            entered.set()
            time.sleep(.12)
            SlowProvider.acquired += 1
            return np.zeros((10, 10, 3), np.uint8)
        def close(self): pass

    manager = CaptureManager(AppConfig(), SlowProvider)
    manager.start()
    assert entered.wait(1)
    began = time.monotonic()
    manager.stop()
    count = SlowProvider.acquired
    time.sleep(.15)
    assert manager.latest() is None
    assert SlowProvider.acquired == count
    assert time.monotonic() - began < .7


def test_capability_does_not_claim_runtime_success_without_session():
    capabilities = capture_capabilities()
    assert capabilities['wgc_implemented']
    assert capabilities['wgc_runtime_verified'] is False
