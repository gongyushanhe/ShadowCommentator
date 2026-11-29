"""Monitor identity and physical placement: no connected layout is assumed."""

from types import SimpleNamespace

from shadowcommentator.overlay import monitors


def screen(device):
    return SimpleNamespace(name=lambda: device)


def test_qt_screen_matching_uses_device_identity_not_enumeration_order():
    second, first = screen("\\\\.\\DISPLAY2"), screen("\\\\.\\DISPLAY1")
    assert monitors.match_screen("\\\\.\\DISPLAY1", [second, first]) is first
    assert monitors.match_screen("display2", [second, first]) is second
    assert monitors.match_screen("DISPLAY3", [second, first]) is None
    assert monitors.match_screen("DISPLAY1", [first, first]) is None


def test_negative_monitor_coordinates_and_mixed_dpi_are_not_globally_scaled(monkeypatch):
    target = monitors.MonitorInfo(10, "\\\\.\\DISPLAY2", (-2560, -1440, 0, 0), dpi=144)
    calls = []
    user = SimpleNamespace(SetWindowPos=lambda *args: calls.append(args) or True)
    monkeypatch.setattr(monitors, "_user_api", lambda: user)
    monkeypatch.setattr(monitors, "window_rect", lambda hwnd: target.physical_rect)
    result = monitors.place_overlay(123, target)
    assert result["placement_ok"]
    assert calls[0][2:6] == (-2560, -1440, 2560, 1440)
    assert target.dpi == 144


def test_native_readback_mismatch_fails_placement(monkeypatch):
    target = monitors.MonitorInfo(10, "DISPLAY2", (1920, 0, 3840, 1080))
    monkeypatch.setattr(monitors, "_user_api", lambda: SimpleNamespace(SetWindowPos=lambda *args: True))
    monkeypatch.setattr(monitors, "window_rect", lambda hwnd: (1280, 0, 2560, 720))
    result = monitors.place_overlay(123, target)
    assert not result["placement_ok"]
    assert not result["native_verified"]
    assert "核验失败" in result["reason"]


def test_disconnected_device_is_not_replaced_by_first_monitor():
    connected = [monitors.MonitorInfo(10, "DISPLAY1", (0, 0, 1920, 1080))]
    assert monitors.find_monitor("DISPLAY2", connected) is None


def test_description_reports_resolution_scale_device_and_primary():
    qt_screen = SimpleNamespace(name=lambda: "DISPLAY2", devicePixelRatio=lambda: 1.5,
                                geometry=lambda: SimpleNamespace(width=lambda: 1707, height=lambda: 960))
    target = monitors.MonitorInfo(10, "DISPLAY2", (-2560, 0, 0, 1440), 144, True)
    description = monitors.screen_description(1, qt_screen, target)
    assert all(value in description for value in ["显示器 2", "DISPLAY2", "2560×1440", "150%", "主屏"])


def test_friendly_qt_names_match_unique_physical_bounds_with_own_dpi():
    from PySide6.QtCore import QRect
    left = SimpleNamespace(name=lambda: "LED MONITOR (2)", devicePixelRatio=lambda: 1.5,
                           geometry=lambda: QRect(-2560, -1440, 1707, 960))
    right = SimpleNamespace(name=lambda: "LED MONITOR (1)", devicePixelRatio=lambda: 1.0,
                            geometry=lambda: QRect(0, 0, 1920, 1080))
    native = [monitors.MonitorInfo(1, "DISPLAY1", (0, 0, 1920, 1080), 96),
              monitors.MonitorInfo(2, "DISPLAY2", (-2560, -1440, 0, 0), 144)]
    assert monitors.match_screen("DISPLAY2", [right, left], native) is left
    assert monitors.monitor_for_screen(left, native) is native[1]
    assert monitors.match_screen("DISPLAY2", [left, left], native) is None
