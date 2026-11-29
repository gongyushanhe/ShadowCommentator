"""Windows 10 transparent overlay. Never imports capture/model components."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .lanes import LaneScheduler, MovingComment
from . import monitors, native

log = logging.getLogger(__name__)


class DanmakuOverlay(QWidget):
    """Main-thread-only overlay; dropping a full lane is preferable to queuing."""

    comment_visible = Signal(str, float, dict)
    comment_failed = Signal(str, str, dict)

    def __init__(self, config: dict | None = None):
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                 | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
                 | Qt.WindowType.WindowTransparentForInput)
        super().__init__(None, flags)
        self.setWindowTitle("ShadowCommentator · 透明弹幕")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.config = {"font_size": 26, "opacity": 90, "speed": 140,
                       "max_comments": 12, "monitor_index": 0, "enabled": True,
                       "target_hwnd": 0, "overlay_follow_game": False,
                       "overlay_monitor_device": "", "remote_streaming": False}
        self._routing_configured = bool(config and any(key in config for key in
                                        ("overlay_follow_game", "overlay_monitor_device")))
        self._location: dict = {"game_window": "", "game_hwnd": 0, "game_monitor": "",
                               "target_monitor": "", "device": "", "physical_rect": None,
                               "qt_rect": None, "dpi": None, "placement_ok": False,
                               "native_verified": False, "standalone": True,
                               "reason": "覆盖层尚未定位"}
        self._positioning = False
        self._scene_revision = 0
        self.scene_retracted_count = 0
        self._position_test_item = None
        self.native_status: dict = {}
        self._renderer = 'per-pixel'
        self._native_attempts: list[dict] = []
        self._native_busy = False
        self._colorkey_attempted = False
        self._native_refresh_pending = False
        self._closing = False
        self._paused = False
        self._last_tick = time.monotonic()
        self._screen = None
        self._font = QFont("Microsoft YaHei UI")
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._scheduler = LaneScheduler(1920, 6)
        self._follow_timer = QTimer(self)
        self._follow_timer.setInterval(250)
        self._follow_timer.timeout.connect(self._refresh_location)
        app = QGuiApplication.instance()
        app.screenAdded.connect(self._screens_changed)
        app.screenRemoved.connect(self._screens_changed)
        self.apply_config(config or {})
        self._follow_timer.start()

    @property
    def active_count(self) -> int:
        return len(self._scheduler.items)

    def occupancy_status(self) -> dict:
        """GUI-thread snapshot; never count queue admission or a position marker.

        ``next_exit_seconds`` is remaining travel time, excluding paused time.
        Runtime consumers receive a plain new dictionary, never Qt objects.
        """
        now = time.monotonic()
        self._prune_expired(now)
        active = len(self._scheduler.items)
        visible_items = []
        window_visible = self.isVisible() and not self.isMinimized()
        origins = ("ai", "companion", "manual", "simulation")
        active_by_origin = dict.fromkeys(origins, 0)
        visible_by_origin = dict.fromkeys(origins, 0)
        for item in self._scheduler.items:
            active_by_origin[item.origin] += 1
        if window_visible:
            viewport = QRectF(self.rect())
            spacing = self._font.pixelSize() + 17
            for item in self._scheduler.items:
                if not item.acknowledged or item.path is None:
                    continue
                baseline = 35 + item.lane * spacing + self._font.pixelSize()
                ink = item.path.boundingRect().translated(item.x, baseline)
                if ink.intersects(viewport):
                    visible_items.append(item)
                    visible_by_origin[item.origin] += 1
        speed = max(0, float(self.config["speed"]))
        exit_times = [max(0, (item.x + item.width + 4) / speed)
                      for item in visible_items] if speed else []
        visible = len(visible_items)
        coverage = [max(0, (item.x + item.width + 4) / speed) for item in visible_items
                    if item.origin in ("ai", "companion")] if speed else []
        ai_exit = [max(0, (item.x + item.width + 4) / speed) for item in visible_items
                   if item.origin == "ai"] if speed else []
        return {"visible": visible, "active": active, "pending": active - visible,
                "capacity": int(self.config["max_comments"]),
                "next_exit_seconds": min(exit_times) if exit_times else None,
                "ai_next_exit_seconds": min(ai_exit) if ai_exit else None,
                "coverage_seconds": max(coverage) if coverage else 0.0,
                "active_by_origin": active_by_origin, "visible_by_origin": visible_by_origin,
                "pending_by_origin": {origin: active_by_origin[origin] - visible_by_origin[origin]
                                      for origin in origins},
                "window_visible": window_visible, "measured_at": now, "paused": self._paused}

    @property
    def paused(self) -> bool:
        return self._paused

    def _screens_changed(self, *_args) -> None:
        self._refresh_location(force=True)

    def set_screen(self, index: int) -> None:
        # Legacy callers may still update the capture index. Explicit overlay
        # routing remains independent and must not be overwritten by that call.
        if not self._routing_configured:
            self.config["monitor_index"] = max(0, int(index))
        self._refresh_location()

    def _geometry_changed(self, *_args) -> None:
        self._refresh_location(force=True)

    def location_status(self) -> dict:
        return dict(self._location)

    def _refresh_location(self, force=False) -> None:
        if self._positioning or self._closing:
            return
        self._positioning = True
        state = dict(self._location)
        try:
            screens = QGuiApplication.screens()
            hwnd = int(self.config.get("target_hwnd", 0))
            follow = bool(self.config.get("overlay_follow_game", False))
            state = {"game_window": "", "game_hwnd": hwnd, "game_monitor": "",
                     "target_monitor": "", "device": "", "physical_rect": None,
                     "qt_rect": None, "dpi": None, "placement_ok": False,
                     "native_verified": False, "standalone": hwnd == 0,
                     "reason": "", "mode": "follow" if follow else "manual"}
            native_windows = sys.platform == "win32" and QGuiApplication.platformName() == "windows"
            native_monitors = monitors.enumerate_monitors() if native_windows else []
            game_monitor = None
            game_error = ""
            if hwnd:
                game_monitor, title, game_error = monitors.window_monitor(hwnd)
                state["game_window"] = title or f"HWND {hwnd}"
                state["game_monitor"] = game_monitor.device if game_monitor else ""
                if game_error:
                    state["reason"] = game_error
                    self._set_location_failure(state)
                    return
            target = game_monitor if follow and hwnd else None
            device = str(self.config.get("overlay_monitor_device", ""))
            if target is None and device:
                target = monitors.find_monitor(device, native_monitors)
                screen = monitors.match_screen(device, screens, native_monitors)
                if screen is not None and target is None:
                    target = monitors.monitor_for_screen(screen, native_monitors)
                if screen is None or (native_windows and target is None):
                    state["reason"] = "所选弹幕显示器已断开或无法映射"
                    self._set_location_failure(state)
                    return
            elif target is not None:
                screen = monitors.match_screen(target.device, screens, native_monitors)
                if screen is None:
                    state["reason"] = "游戏显示器无法按设备名映射到 Qt 屏幕"
                    self._set_location_failure(state)
                    return
            else:
                index = int(self.config.get("monitor_index", 0))
                if not screens or index < 0 or index >= len(screens):
                    state["reason"] = "独立测试显示器已断开"
                    self._set_location_failure(state)
                    return
                screen = screens[index]
                target = monitors.monitor_for_screen(screen, native_monitors)
                if native_windows and target is None:
                    state["reason"] = "所选 Qt 屏幕无法映射到 Win32 设备"
                    self._set_location_failure(state)
                    return
            state["device"] = target.device if target else screen.name()
            state["target_monitor"] = state["device"]
            state["qt_screen_name"] = screen.name()
            state["qt_mapping"] = "device_name" if monitors.normalize_device(screen.name()) == monitors.normalize_device(state["device"]) else "unique_physical_bounds"
            state["physical_rect"] = target.physical_rect if target else None
            state["dpi"] = target.dpi if target else round(screen.devicePixelRatio() * 96)
            geometry = screen.geometry()
            state["qt_rect"] = (geometry.x(), geometry.y(), geometry.width(), geometry.height())
            changed = self._screen is not screen or self.geometry() != geometry
            if self._screen is not screen:
                if self._screen is not None:
                    try:
                        self._screen.geometryChanged.disconnect(self._geometry_changed)
                    except (RuntimeError, TypeError):
                        pass
                self._screen = screen
                screen.geometryChanged.connect(self._geometry_changed)
            if changed or force:
                self.clear(reason="monitor_changed")
                if self.windowHandle():
                    self.windowHandle().setScreen(screen)
                self.setGeometry(geometry)  # QScreen is already in Qt logical coordinates.
                self._reset_lanes()
            if native_windows:
                actual = monitors.window_rect(int(self.winId()))
                if changed or force or actual != target.physical_rect:
                    state.update(monitors.place_overlay(int(self.winId()), target))
                else:
                    state.update({"placement_ok": True, "native_verified": True,
                                  "readback_rect": actual})
            else:
                # Unit-test/offscreen only; never advertised as native placement.
                state.update({"placement_ok": not hwnd, "native_verified": False})
            if state["placement_ok"] and not hwnd:
                state["reason"] = "未选择游戏窗口，独立测试显示器"
            self._location = state
            if state["placement_ok"]:
                if self.config["enabled"] and not self.isVisible():
                    self._prepare_native_window()
                    self.show()
            else:
                self._set_location_failure(state)
        except Exception as exc:
            self._set_location_failure({**state, "placement_ok": False,
                                        "reason": f"显示器定位失败：{exc}"})
            log.exception("Overlay monitor placement failed")
        finally:
            self._positioning = False

    def _set_location_failure(self, state: dict) -> None:
        self._location = state
        self.clear(reason="placement_failed")
        self.hide()

    def _reset_lanes(self) -> None:
        spacing = self._font.pixelSize() + 17
        lanes = max(1, int(max(80, self.height() * .43 - 32) / spacing))
        self._scheduler = LaneScheduler(self.width(), lanes,
                                        int(self.config["max_comments"]))

    def apply_config(self, config: dict) -> None:
        previous_font = int(self.config["font_size"])
        previous_remote = bool(self.config["remote_streaming"])
        if any(key in config for key in ("overlay_follow_game", "overlay_monitor_device")):
            self._routing_configured = True
        previous_route = tuple(self.config[key] for key in
                               ("monitor_index", "target_hwnd", "overlay_follow_game", "overlay_monitor_device"))
        self.config.update({k: v for k, v in config.items() if k in self.config})
        self.config["font_size"] = min(48, max(12, int(self.config["font_size"])))
        self.config["opacity"] = min(100, max(10, int(self.config["opacity"])))
        self.config["speed"] = min(500, max(20, float(self.config["speed"])))
        self.config["max_comments"] = min(40, max(1, int(self.config["max_comments"])))
        self._font.setPixelSize(int(self.config["font_size"]))
        self._font.setWeight(QFont.Weight.DemiBold)
        current_route = tuple(self.config[key] for key in
                              ("monitor_index", "target_hwnd", "overlay_follow_game", "overlay_monitor_device"))
        if self._screen is None or previous_route != current_route:
            self._refresh_location(force=True)
        if previous_font != self.config["font_size"]:
            # Clearing on a font change prevents newly enlarged text overlapping.
            self.clear(reason="font_changed")
            self._reset_lanes()
        self._scheduler.limit = int(self.config["max_comments"])
        removed = self._scheduler.items[self._scheduler.limit:]
        self._scheduler.items[:] = self._scheduler.items[:self._scheduler.limit]
        for item in removed:
            self._failed(item, "limit_changed")
        remote_changed = previous_remote != bool(self.config["remote_streaming"])
        if remote_changed:
            if not self.config["remote_streaming"]:
                # A per-pixel window started for streaming has never attempted
                # the Win10 capture-exclusion compatibility render path yet.
                was_visible = self.isVisible()
                if was_visible:
                    self.hide()
                self._prepare_native_window()
                if was_visible and self.config["enabled"] and self._location.get("placement_ok"):
                    self.show()
            else:
                self._apply_native_styles('remote_streaming_enabled')
        if self.config["enabled"] and self._location.get("placement_ok"):
            if not self.isVisible():
                self._prepare_native_window()
                self.show()
        else:
            self.clear(reason="disabled")
            self.hide()
        if self._renderer == 'color-key' and self.isVisible() and not remote_changed:
            self._apply_native_styles('settings')
        self.update()

    def add_comment(self, text: str, color: str | None = None, *, trace_id: str = "",
                    expires_at: float | None = None, start_visible: bool = False,
                    scene_revision: int | None = None, origin: str = "ai") -> bool:
        text = " ".join(str(text).split())[:100]
        self._refresh_location()
        failure = ("empty" if not text else "paused" if self._paused else
                   "disabled" if not self.config["enabled"] else
                   "placement_failed" if not self._location.get("placement_ok") else
                   "场景已失效" if scene_revision is not None and scene_revision < self._scene_revision else
                   "expired" if expires_at is not None and time.monotonic() >= expires_at else "")
        if failure:
            if trace_id:
                self.comment_failed.emit(trace_id, failure, self.location_status())
            return False
        metrics = QFontMetricsF(self._font)
        width = metrics.horizontalAdvance(text) + 8
        # Legacy color/start_visible arguments remain accepted, but all ordinary
        # comments are white and enter from the right. Only position tests center.
        item = self._scheduler.add(text, width, "#ffffff")
        if item is None:
            if trace_id:
                self.comment_failed.emit(trace_id, "lanes_full", self.location_status())
            return False
        path = QPainterPath()
        path.addText(QPointF(0, 0), self._font, text)
        item.path = path
        item.trace_id = str(trace_id)
        item.expires_at = expires_at
        item.scene_revision = scene_revision
        item.origin = origin if origin in ("ai", "companion", "manual", "simulation") else "ai"
        if not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()
        self.update()
        return True

    def add_position_test(self, text: str = "测试弹幕显示位置", *, trace_id: str = "") -> bool:
        self._refresh_location()
        failure = ("disabled" if not self.config["enabled"] else
                   "placement_failed" if not self._location.get("placement_ok") else "")
        if failure:
            if trace_id:
                self.comment_failed.emit(trace_id, failure, self.location_status())
            return False
        text = " ".join(str(text).split())[:80]
        if not text:
            if trace_id:
                self.comment_failed.emit(trace_id, "empty", self.location_status())
            return False
        path = QPainterPath()
        path.addText(QPointF(0, 0), self._font, text)
        width = QFontMetricsF(self._font).horizontalAdvance(text)
        if self._position_test_item is not None:
            self._failed(self._position_test_item, "replaced")
        self._position_test_item = MovingComment(text, width, max(0, (self.width() - width) / 2),
                                               -1, "#ffffff", path,
                                               trace_id=str(trace_id), expires_at=time.monotonic() + 5)
        self._last_tick = time.monotonic()
        self._timer.start()
        self.update()
        return True

    def pause(self, paused: bool = True) -> None:
        self._paused = bool(paused)
        self._last_tick = time.monotonic()
        if paused and self._position_test_item is None:
            self._timer.stop()
        elif self.active_count or self._position_test_item is not None:
            self._timer.start()

    def clear(self, reason: str = "cleared") -> None:
        for item in self._scheduler.items:
            self._failed(item, reason)
        self._scheduler.clear()
        if self._position_test_item is not None:
            self._failed(self._position_test_item, reason)
        self._position_test_item = None
        self._timer.stop()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        delta = now - self._last_tick
        self._last_tick = now
        before = list(self._scheduler.items)
        self._prune_expired(now)
        if not self._paused:
            self._scheduler.advance(delta, self.config["speed"])
        for item in before:
            if item not in self._scheduler.items and not item.acknowledged:
                self._failed(item, "expired" if item.expires_at is not None and now >= item.expires_at else "left_before_visible")
        if not self.active_count and self._position_test_item is None:
            self._timer.stop()
        self.update()

    def _failed(self, item: MovingComment, reason: str) -> None:
        if item.trace_id and not item.acknowledged:
            self.comment_failed.emit(item.trace_id, reason, self.location_status())
            item.acknowledged = True  # A terminal outcome is emitted only once.

    def cancel_trace(self, trace_id: str, reason: str = "输出过期") -> None:
        for item in list(self._scheduler.items):
            if item.trace_id == trace_id and not item.acknowledged:
                self._scheduler.items.remove(item)
                self._failed(item, reason)
        position_item = self._position_test_item
        if position_item is not None and position_item.trace_id == trace_id and not position_item.acknowledged:
            self._failed(position_item, reason)
            self._position_test_item = None
        if not self.active_count and self._position_test_item is None:
            self._timer.stop()
        self.update()

    def invalidate_ai_scene(self, new_revision: int) -> int:
        """Retract stale scene-bound AI, including already painted text.

        Untagged manual/simulated/legacy comments keep their full scroll route.
        This only changes content, never geometry, native handles or focus.
        """
        revision = max(self._scene_revision, int(new_revision))
        if revision == self._scene_revision:
            return 0
        self._scene_revision = revision
        removed = 0
        for item in list(self._scheduler.items):
            if item.origin == "ai" and item.scene_revision is not None and item.scene_revision < revision:
                self._scheduler.items.remove(item)
                removed += 1
                self._failed(item, "场景已失效")
        self.scene_retracted_count += removed
        if not self.active_count and self._position_test_item is None:
            self._timer.stop()
        self.update()
        return removed

    def clear_origin(self, origin: str) -> int:
        removed = 0
        for item in list(self._scheduler.items):
            if item.origin == origin:
                self._scheduler.items.remove(item)
                removed += 1
                self._failed(item, "origin_cleared")
        if not self.active_count and self._position_test_item is None:
            self._timer.stop()
        self.update()
        return removed

    def _prune_expired(self, now: float) -> None:
        for item in list(self._scheduler.items):
            if not item.acknowledged and item.expires_at is not None and now >= item.expires_at:
                self._scheduler.items.remove(item)
                self._failed(item, "expired")
        if self._position_test_item is not None and now >= self._position_test_item.expires_at:
            self._failed(self._position_test_item, "expired")
            self._position_test_item = None

    def paintEvent(self, _event) -> None:
        now = time.monotonic()
        self._prune_expired(now)
        painter = QPainter(self)
        if self._renderer == 'color-key':
            # Opaque backing pixels use one reserved key. Win32 removes this color,
            # while global alpha applies to the text without tinting the background.
            painter.fillRect(self.rect(), QColor(1, 2, 3))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setOpacity(1 if self._renderer == 'color-key' else self.config["opacity"] / 100)
        spacing = self._font.pixelSize() + 17
        painted: list[MovingComment] = []
        items = list(self._scheduler.items)
        if self._position_test_item is not None:
            items.append(self._position_test_item)
        for item in items:
            baseline = (self.height() + self._font.pixelSize()) / 2 if item.lane < 0 else 35 + item.lane * spacing + self._font.pixelSize()
            painter.save()
            painter.translate(item.x, baseline)
            outline = QPen(QColor(0, 0, 0, 110), 1.0,
                           Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                           Qt.PenJoinStyle.RoundJoin)
            outline.setCosmetic(True)
            # Put the faint outline underneath: drawing a thick pen after the
            # fill used to swallow narrow white strokes, especially in Chinese.
            painter.strokePath(item.path, outline)
            painter.fillPath(item.path, QColor("#ffffff"))
            painter.restore()
            ink = item.path.boundingRect().translated(item.x, baseline)
            if ink.intersects(QRectF(self.rect())):
                painted.append(item)
        painter.end()
        # Submission at x=viewport.width() is not a display acknowledgement.
        # ACK only once the actual glyph bounds enter a visible, placed window.
        if self.isVisible() and not self.isMinimized() and self._location.get("placement_ok"):
            finished = time.monotonic()
            for item in painted:
                if not item.acknowledged and (item.expires_at is None or finished < item.expires_at):
                    item.acknowledged = True
                    if item.trace_id:
                        self.comment_visible.emit(item.trace_id, finished, self.location_status())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._native_busy:
            self._apply_native_styles('shown')
        if hasattr(self, "_positioning") and not self._positioning:
            self._refresh_location(force=True)

    def _prepare_native_window(self) -> None:
        if self._native_busy:
            return
        self._apply_native_styles('created_hidden')
        if (sys.platform == 'win32' and QGuiApplication.platformName() == 'windows'
                and not self.config['remote_streaming']
                and not self.native_status.get('exclude_from_capture') and not self._colorkey_attempted
                and self.native_status.get('windows_build', 0) >= 19041):
            self._colorkey_attempted = True
            self._native_busy = True
            old_hwnd = int(self.winId())
            try:
                self.destroy()
                self._renderer = 'color-key'
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
                self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
                self.create()
                self._apply_native_styles('color-key_recreated')
                self.native_status['previous_hwnd'] = old_hwnd
                if not self.native_status.get('exclude_from_capture'):
                    # Do not keep an unverified alternative render path.
                    self.destroy()
                    self._renderer = 'per-pixel'
                    self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                    self.create()
                    self._apply_native_styles('per-pixel_restored')
            except Exception:
                log.exception('Color-key compatibility attempt failed')
                self.destroy()
                self._renderer = 'per-pixel'
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self.create()
                self._apply_native_styles('compatibility_error_restored')
            finally:
                self._native_busy = False

    def _apply_native_styles(self, stage='refresh') -> None:
        if sys.platform != "win32" or QGuiApplication.platformName() != 'windows':
            self.native_status = {"platform": "non-Windows", "verified": False}
            return
        try:
            details = native.configure(int(self.winId()), colorkey=self._renderer == 'color-key',
                                       opacity=int(self.config['opacity']),
                                       exclude_from_capture=not bool(self.config['remote_streaming']))
            details.update({'renderer': self._renderer, 'stage': stage,
                            'qt_translucent': self.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
                            'qt_visible': self.isVisible()})
            self._native_attempts.append(dict(details))
            self._native_attempts[:] = self._native_attempts[-8:]
            self.native_status = {**details, 'attempts': list(self._native_attempts)}
            log.info("Overlay native configuration: %s", self.native_status)
        except Exception as exc:
            self.native_status = {"error": str(exc), "verified": False}
            log.exception("Unable to apply overlay Win32 styles")

    def event(self, event):
        result = super().event(event)
        if (event.type() == QEvent.Type.WinIdChange and hasattr(self, '_native_busy')
                and not self._native_busy and not self._native_refresh_pending and not self._closing):
            self._native_refresh_pending = True
            self.native_status = {**self.native_status, 'exclude_from_capture': False, 'pixel_verified': False}
            QTimer.singleShot(0, self._native_handle_changed)
        return result

    def _native_handle_changed(self):
        self._native_refresh_pending = False
        if not self._closing and self.isVisible():
            self._apply_native_styles('native_handle_changed')
            self._refresh_location(force=True)

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32":
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084:  # WM_NCHITTEST / HTTRANSPARENT
                    return True, -1
                if msg.message == 0x0021:  # WM_MOUSEACTIVATE / MA_NOACTIVATE
                    return True, 3
            except (TypeError, ValueError):
                pass
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event) -> None:
        self._closing = True
        self._follow_timer.stop()
        self.clear()
        super().closeEvent(event)
