"""Native affinity contracts and transparency lifecycle, no real user input."""
import ctypes

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from shadowcommentator.overlay import native
from shadowcommentator.overlay.window import DanmakuOverlay


def test_affinity_captures_set_error_before_read_changes_it():
    class API:
        def SetWindowDisplayAffinity(self, hwnd, mode):
            ctypes.set_last_error(8)
            return False
        def GetWindowDisplayAffinity(self, hwnd, pointer):
            pointer._obj.value = 0
            ctypes.set_last_error(123)
            return True
    result = native.affinity(100, user=API())
    assert result['set_error'] == 8
    assert result['get_error'] == 123
    assert not result['api_confirmed']


def test_affinity_requires_readback_match():
    class API:
        value = 0
        def SetWindowDisplayAffinity(self, hwnd, mode):
            return True
        def GetWindowDisplayAffinity(self, hwnd, pointer):
            pointer._obj.value = self.value
            return True
    api = API()
    assert not native.affinity(100, user=api)['api_confirmed']
    api.value = 17
    assert native.affinity(100, user=api)['api_confirmed']


def test_disabled_overlay_remains_hidden_until_enabled_and_does_not_queue():
    app = QApplication.instance() or QApplication([])
    overlay = DanmakuOverlay({'enabled': False})
    assert not overlay.isVisible()
    assert not overlay.add_comment('关闭时不接受')
    overlay.apply_config({'enabled': True})
    app.processEvents()
    assert overlay.isVisible()
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    overlay.apply_config({'opacity': 10})
    assert overlay.config['opacity'] == 10
    overlay.apply_config({'enabled': False})
    assert overlay.active_count == 0
    overlay.close()
    app.processEvents()
