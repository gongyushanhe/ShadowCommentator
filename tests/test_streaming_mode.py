"""UU visibility deliberately disables display affinity, never capture safeguards."""
from types import SimpleNamespace

import pytest

from shadowcommentator.config import AppConfig, ConfigStore
from shadowcommentator.capture import CaptureManager, CaptureSafetyError
from shadowcommentator.capture.manager import MSSCaptureProvider
from shadowcommentator.overlay import native


def test_streaming_mode_persists_without_persisting_runtime_exclusion(tmp_path):
    store = ConfigStore(tmp_path)
    config = AppConfig(remote_streaming=True, target_hwnd=123,
                       capture_exclusion_verified=True, ollama_url='http://127.0.0.1:15000')
    store.save(config)
    saved = store.load()
    assert saved.remote_streaming is True and saved.target_hwnd == 123
    assert not saved.capture_exclusion_verified
    assert saved.ollama_url == config.ollama_url
    assert not AppConfig().remote_streaming


def test_streaming_native_requests_none_and_does_not_claim_exclusion(monkeypatch):
    class API:
        def GetWindowLongPtrW(self, *args): return 1
        def SetWindowLongPtrW(self, *args): return 1
        def SetWindowPos(self, *args): return 1
        def SetLayeredWindowAttributes(self, *args): return 1
    monkeypatch.setattr(native, 'user_api', lambda: API())
    monkeypatch.setattr(native, 'context', lambda *args: dict(windows_build=19045, valid=True,
                         owned_by_process=True, top_level=True, dwm_composing=True,
                         window_thread=1, calling_thread=1))
    requests = []
    def affinity(hwnd, mode=0x11, user=None):
        requests.append(mode)
        return {'api_confirmed': True, 'set_error': 0, 'read_affinity': mode}
    monkeypatch.setattr(native, 'affinity', affinity)
    streaming = native.configure(123, exclude_from_capture=False, colorkey=True)
    assert requests == [0]
    assert streaming['streaming_visible'] and not streaming['exclude_from_capture']
    assert not streaming['exclusion_requested']
    local = native.configure(123)
    assert requests == [0, 0x11] and local['exclude_from_capture']
    assert not local['streaming_visible']


@pytest.mark.parametrize('backend', ['auto', 'wgc', 'mss'])
def test_streaming_without_game_window_cannot_capture_desktop(backend):
    # Even an erroneous stale verified flag cannot enable desktop capture.
    config = AppConfig(remote_streaming=True, capture_exclusion_verified=True,
                       capture_backend=backend, target_hwnd=0)
    with pytest.raises(CaptureSafetyError):
        CaptureManager._production_provider(config)


def test_streaming_mss_direct_entry_is_also_blocked():
    with pytest.raises(CaptureSafetyError):
        MSSCaptureProvider(AppConfig(remote_streaming=True, capture_exclusion_verified=True))


def test_streaming_window_wgc_allowed_but_fallback_has_no_exclusion(monkeypatch):
    configs = []
    def provider(config):
        configs.append(config)
        return SimpleNamespace(name='test-window')
    monkeypatch.setattr('shadowcommentator.capture.manager.WGCCaptureProvider', provider)
    config = AppConfig(remote_streaming=True, capture_exclusion_verified=True,
                       target_hwnd=123, capture_backend='wgc')
    assert CaptureManager._production_provider(config).name == 'test-window'
    assert not configs[0].capture_exclusion_verified
    assert config.capture_exclusion_verified  # No mutation of caller-owned config.


def test_streaming_auto_wgc_failure_never_falls_back_to_visible_desktop(monkeypatch):
    def unavailable(config):
        raise RuntimeError('synthetic WGC failure')
    monkeypatch.setattr('shadowcommentator.capture.wgc.WGCCaptureProvider', unavailable)
    config = AppConfig(remote_streaming=True, capture_exclusion_verified=True, target_hwnd=123)
    with pytest.raises(CaptureSafetyError, match='MSS'):
        CaptureManager._production_provider(config)


def test_switch_stops_capture_before_removing_affinity():
    from shadowcommentator.app.main import ApplicationController
    app = ApplicationController.__new__(ApplicationController)
    app.config = AppConfig(capture_exclusion_verified=True)
    order, sent = [], []
    app.runtime = SimpleNamespace(invalidate_capture=lambda: order.append('stop'),
                                  send=lambda *args: sent.append(args))
    app.overlay = SimpleNamespace(apply_config=lambda config: order.append('affinity'),
                      set_screen=lambda index: None,
                      native_status={'exclude_from_capture': False, 'streaming_visible': True})
    app.panel = SimpleNamespace(update_status=lambda patch: None)
    app.save_timer = SimpleNamespace(start=lambda: None)
    app.action('settings_changed', {'remote_streaming': True})
    assert order == ['stop', 'affinity']
    assert app.config.remote_streaming and not app.config.capture_exclusion_verified
    assert sent[-1][1]['remote_streaming'] and not sent[-1][1]['capture_exclusion_verified']
