from __future__ import annotations

import argparse
import logging
from pathlib import Path
import platform
import sys
import time
from uuid import uuid4

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from shadowcommentator.app.logging_setup import setup_logging
from shadowcommentator.app.runtime import Runtime, RuntimeSignals
from shadowcommentator.config import AppConfig, ConfigStore
from shadowcommentator.contracts import Comment, EventType
from shadowcommentator.overlay.window import DanmakuOverlay
from shadowcommentator.ui.panel import ControlPanel

log = logging.getLogger(__name__)

SIMULATIONS = {
    "EXPLORING": "模拟跑图 · 这条弹幕用于检查移动和轨道分配。",
    "COMBAT": "模拟战斗 · 留意多条弹幕是否平滑通过。",
    "BOSS_FIGHT": "模拟 Boss 战 · 缩短弹幕，留出视野。",
    "PLAYER_HIT": "模拟受伤 · 测试提醒样式。",
    "PLAYER_DEATH": "模拟死亡 · 这次不计入真实死亡记录。",
    "BOSS_DEFEATED": "模拟胜利 · 测试庆祝样式。",
    "SCENE_CHANGED": "模拟场景切换 · 新画面已准备好。",
}


class ApplicationController:
    def __init__(self, application: QApplication, data_dir: Path, *, show_panel: bool = True):
        self.application = application
        self.store = ConfigStore(data_dir)
        self.config = self.store.load()
        self.signals = RuntimeSignals()
        self.overlay = DanmakuOverlay(self.config.model_dump())
        self.config.capture_exclusion_verified = bool(self.overlay.native_status.get("exclude_from_capture", False))
        self.panel = ControlPanel(self.action, self.config.model_dump())
        self.runtime = Runtime(self.config, data_dir, self.signals)
        self.signals.status.connect(self.panel.update_status)
        self.signals.windows.connect(self.panel.set_windows)
        self.signals.comment.connect(self.display_comment)
        self._ui_scene_revision = int(getattr(self.runtime, "scene_revision", 0))
        if hasattr(self.signals, "scene_invalidated"):
            self.signals.scene_invalidated.connect(self.on_scene_invalidated)
        self.pending_ui = {}
        self.pending_local = {}
        from shadowcommentator.comments.companion import CompanionFloor
        self.companion_floor = CompanionFloor()
        self.pending_companion = {}
        self.overlay.comment_visible.connect(self.on_comment_visible)
        self.overlay.comment_failed.connect(self.on_comment_failed)
        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(400)
        self.save_timer.timeout.connect(self.persist_settings)
        self.poll_timer = QTimer()
        self.poll_timer.setInterval(250)
        self.poll_timer.timeout.connect(self.update_overlay_count)
        self.poll_timer.start()
        self.demo_timer = QTimer()
        self.demo_timer.setInterval(4000)
        self.demo_timer.timeout.connect(self.demo_tick)
        self.demo_index = 0
        self.paused = False
        self.panel.update_status({"platform": self.platform_status(), "capturing": False, "capture": "尚未采集 · 需手动开启",
                                  "event": "等待观察 · 可以先手动测试", "model": "正在检查本地 Ollama…"})
        if show_panel:
            self.panel.show()
        if self.config.enabled:
            self.overlay.show()
        if self.config.remote_streaming:
            self.update_streaming_feedback()
        elif not self.overlay.native_status.get("exclude_from_capture", False):
            self.panel.update_status({"error": "覆盖层排除未通过：请选择指定窗口 WGC；不安全的 MSS/显示器回退会被阻断。"})
        self.runtime.start()
        application.aboutToQuit.connect(self.shutdown)

    @staticmethod
    def platform_status() -> str:
        if sys.platform == "win32":
            version = sys.getwindowsversion()
            return (f"Windows {version.major}.{version.minor} · build {version.build} · "
                    f"WGC 窗口 API {'系统符合条件' if version.build >= 18362 else '不支持'} · 后端启动后核验")
        return f"{platform.system()} · Windows 10 专属行为尚未验证"

    def update_overlay_count(self) -> None:
        self.runtime.active_count = self.overlay.active_count
        for trace_id, (comment, generation) in list(self.pending_ui.items()):
            if generation != self.runtime.generation or time.monotonic() >= comment.expires_at:
                self.overlay.cancel_trace(trace_id, '输出过期')
        for trace_id, (_, deadline) in list(self.pending_local.items()):
            if time.monotonic() >= deadline:
                self.overlay.cancel_trace(trace_id, 'paint_timeout')
                self.on_comment_failed(trace_id, 'paint_timeout', self.overlay.location_status())
        location = self.overlay.location_status()
        self.panel.update_status({key:location.get(key,'—') for key in ('game_window','game_monitor','target_monitor')})
        verified = bool(self.overlay.native_status.get("exclude_from_capture", False))
        if verified != self.config.capture_exclusion_verified:
            self.config.capture_exclusion_verified = verified
            self.runtime.send("settings_changed", self.config.model_dump())
        if hasattr(self.overlay, "occupancy_status"):
            snapshot = self.overlay.occupancy_status()
        else:
            # Older testing adapters provide only the pre-existing active count.
            snapshot = {"visible": 0, "active": self.overlay.active_count,
                        "pending": self.overlay.active_count,
                        "capacity": getattr(self.config, "max_comments", 12),
                        "next_exit_seconds": None, "measured_at": time.monotonic(),
                        "paused": getattr(self, "paused", False)}
        if self._update_companion(snapshot) and hasattr(self.overlay, "occupancy_status"):
            snapshot = self.overlay.occupancy_status()
        self.runtime.overlay_snapshot = dict(snapshot)
        self.runtime.active_count = self.overlay.active_count
        target = int(getattr(self.config, "target_visible", 0))
        by_origin = snapshot.get("visible_by_origin", {})
        ai_visible = by_origin.get("ai", snapshot["visible"])
        companion_visible = by_origin.get("companion", 0)
        summary = f"画面AI {ai_visible} /目标{target} ·陪聊{companion_visible}"
        self.panel.update_status({"overlay": summary})

    def _companion_observing(self) -> bool:
        return bool(getattr(getattr(self.runtime, "capture", None), "running", False))

    def _cancel_companion(self) -> int:
        floor = getattr(self, "companion_floor", None)
        if floor is None:
            return 0
        floor.cancel()
        pending = getattr(self, "pending_companion", {})
        traces = list(pending)
        pending.clear()
        for trace_id in traces:
            if hasattr(self.overlay, "cancel_trace"):
                self.overlay.cancel_trace(trace_id, "companion_cancelled")
        return self.overlay.clear_origin("companion") if hasattr(self.overlay, "clear_origin") else 0

    def _update_companion(self, snapshot: dict) -> bool:
        floor = getattr(self, "companion_floor", None)
        if floor is None:
            return False
        now = time.monotonic()
        observing, paused = self._companion_observing(), bool(getattr(self, "paused", False))
        if not floor.eligible(self.config, observing=observing, paused=paused):
            changed = bool(self._cancel_companion())
            floor.offer(self.config, snapshot, observing=observing, paused=paused, now=now)
        else:
            changed = False
            pending = self.pending_companion
            for trace_id, (_comment, deadline) in list(pending.items()):
                if now >= deadline:
                    if hasattr(self.overlay, "cancel_trace"):
                        self.overlay.cancel_trace(trace_id, "paint_timeout")
                    self.on_comment_failed(trace_id, "paint_timeout", self.overlay.location_status())
            candidate = floor.offer(self.config, snapshot, observing=observing, paused=paused, now=now)
            if candidate is not None:
                pending[candidate.trace_id] = (candidate, min(candidate.expires_at, now + 3))
                self.display_comment(candidate)
                changed = True
        self.panel.update_status({"companion_shown": floor.shown_count, "companion_status": floor.reason})
        return changed

    def _display_companion(self, comment: Comment) -> None:
        floor = getattr(self, "companion_floor", None)
        pending = getattr(self, "pending_companion", {}).get(comment.trace_id)
        if floor is None or pending is None:
            return
        now = time.monotonic()
        if not floor.eligible(self.config, observing=self._companion_observing(), paused=bool(getattr(self, "paused", False))):
            self._cancel_companion()
            return
        if now >= min(comment.expires_at, pending[1]):
            self.on_comment_failed(comment.trace_id, "expired", self.overlay.location_status())
            return
        text = comment.text if comment.text.startswith("【陪聊】") else "【陪聊】" + comment.text
        if not self.overlay.add_comment(text, trace_id=comment.trace_id,
                                        expires_at=min(comment.expires_at, pending[1]),
                                        scene_revision=None, origin="companion"):
            self.on_comment_failed(comment.trace_id, "submission_failed", self.overlay.location_status())

    def persist_settings(self) -> None:
        try:
            self.store.save(self.config)
        except OSError as exc:
            self.panel.update_status({"event": f"配置保存失败：{exc}"})

    def action(self, action: str, payload: dict) -> None:
        try:
            if action == "settings_changed":
                previous = self.config
                desired = AppConfig.model_validate({**self.config.model_dump(), **payload})
                remote_changed = previous.remote_streaming != desired.remote_streaming
                if remote_changed:
                    # End any desktop acquisition before removing display affinity.
                    self.runtime.invalidate_capture()
                    self.panel.update_status({'capturing': False, 'capture': '显示模式已切换 · 请手动开始观察'})
                self.config = desired
                self.overlay.apply_config(self.config.model_dump())
                self.config.capture_exclusion_verified = bool(self.overlay.native_status.get('exclude_from_capture', False))
                self.overlay.set_screen(self.config.monitor_index)
                floor = getattr(self, "companion_floor", None)
                if floor is not None and not floor.eligible(self.config, observing=self._companion_observing(),
                                                             paused=bool(getattr(self, "paused", False))):
                    self._cancel_companion()
                self.save_timer.start()
                self.runtime.send(action, self.config.model_dump())
                if remote_changed:
                    self.update_streaming_feedback()
            elif action == "test_overlay_position":
                trace_id = 'local-' + uuid4().hex
                self.pending_local[trace_id] = (None, time.monotonic() + 3)
                self.panel.update_status({'test_overlay': '位置测试等待绘制确认…'})
                if not self.overlay.add_position_test(trace_id=trace_id):
                    self.on_comment_failed(trace_id, 'submission_failed', self.overlay.location_status())
            elif action == "toggle_overlay":
                enabled = bool(payload.get("enabled", not self.config.enabled))
                self.action("settings_changed", {"enabled": enabled})
                self.overlay.setVisible(enabled)
            elif action == "pause_overlay":
                self.paused = bool(payload.get("paused", not self.paused))
                self.runtime.overlay_paused = self.paused
                self.overlay.pause(self.paused)
                if self.paused:
                    self._cancel_companion()
            elif action == "clear_overlay":
                self.overlay.clear()
            elif action == "manual_comment":
                text = str(payload.get("text", "")).strip()[:80]
                if text:
                    self.display_comment(Comment(text=text, simulated=True, origin="manual"))
            elif action == "simulate":
                self.simulate(str(payload.get("event_type", "EXPLORING")))
            elif action in ("toggle_simulation", "simulation_mode"):
                if payload.get("enabled", False):
                    self.start_demo()
                else:
                    self.demo_timer.stop()
            elif action == "stop_capture":
                self._cancel_companion()
                self.runtime.send(action)
                self.panel.update_status({"capture": "已停止采集", "capturing": False})
            elif action == "start_capture":
                if self.config.benchmark_mode == "overlay":
                    self.panel.update_status({"capture": "B 模式：仅弹幕，捕获和 AI 已停止", "capturing": False})
                    return
                self.demo_timer.stop()
                self.runtime.send(action)
                self.panel.update_status({"capture": "正在启动游戏画面捕获…", "capturing": True,
                                          "event": "等待真实游戏识别 · 尚无结果",
                                          "ai_state": "正在检查捕获与推理条件"})
            elif action == "reset_memory":
                if QMessageBox.question(self.panel, "重置 AI 记忆", "删除本项目保存的真实会话、事件和陪玩记忆？") == QMessageBox.StandardButton.Yes:
                    self.runtime.send(action)
            elif action == "import_knowledge":
                if payload.get("path"):
                    self.runtime.send(action, payload)
            else:
                self.runtime.send(action, payload)
        except Exception as exc:
            log.exception("界面操作失败: %s", action)
            self.panel.update_status({"event": f"操作失败：{str(exc)[:160]}"})

    def _current_scene_revision(self) -> int | None:
        revisions = [getattr(self.runtime, "scene_revision", None),
                     getattr(self, "_ui_scene_revision", None)]
        known = [int(value) for value in revisions if value is not None]
        return max(known) if known else None

    def _scene_comment_stale(self, comment) -> bool:
        revision = getattr(comment, "scene_revision", None)
        current = self._current_scene_revision()
        return (getattr(comment, "origin", "ai") == "ai" and not comment.simulated
                and revision is not None and current is not None
                and revision < current)

    def on_scene_invalidated(self, new_revision: int) -> None:
        current = self._current_scene_revision()
        revision = max(int(new_revision), current if current is not None else 0)
        self._ui_scene_revision = revision
        if hasattr(self.overlay, "invalidate_ai_scene"):
            removed = self.overlay.invalidate_ai_scene(revision)
            log.info('AI scene overlay invalidated: revision=%s removed=%s', revision, removed)
        for trace_id, (comment, _generation) in list(self.pending_ui.items()):
            if self._scene_comment_stale(comment):
                if hasattr(self.overlay, "cancel_trace"):
                    self.overlay.cancel_trace(trace_id, "场景已失效")
                self.on_comment_failed(trace_id, "场景已失效", self.overlay.location_status())

    def display_comment(self, comment: Comment) -> None:
        candidate = comment[1] if isinstance(comment, tuple) else comment
        if getattr(candidate, "origin", "ai") == "companion":
            self._display_companion(candidate)
            return
        generation = self.runtime.generation
        if isinstance(comment, tuple):
            generation, comment = comment
            if generation != self.runtime.generation:
                if comment.trace_id:
                    self.runtime.send('comment_failed',{'trace_id':comment.trace_id,'reason':'输出过期'})
                return
        if self._scene_comment_stale(comment):
            if comment.trace_id:
                self.runtime.send('comment_failed', {'trace_id': comment.trace_id, 'reason': '场景已失效'})
            return
        origin = getattr(comment, "origin", "ai")
        if comment.simulated and origin == "ai":
            origin = "simulation"
        if time.monotonic() >= comment.expires_at:
            if comment.trace_id and origin == "ai":
                self.runtime.send('comment_failed',{'trace_id':comment.trace_id,'reason':'输出过期'})
            return
        location = self.overlay.location_status() if hasattr(self.overlay,'location_status') else {}
        if comment.trace_id and origin == "ai" and (not location.get('placement_ok') or (location.get('standalone') and not comment.simulated)):
            self.runtime.send('comment_failed',{'trace_id':comment.trace_id,'reason':'显示器定位失败','location':location})
            return
        text = f"【模拟】{comment.text}" if comment.simulated else comment.text
        if comment.trace_id and origin == "ai":
            self.pending_ui[comment.trace_id] = (comment, generation)
            self.runtime.send('comment_submitted',{'trace_id':comment.trace_id,'at':time.monotonic()})
            scene_revision = None if comment.simulated else getattr(comment, "scene_revision", None)
            if not self.overlay.add_comment(text,trace_id=comment.trace_id,expires_at=comment.expires_at,
                                            scene_revision=scene_revision, origin=origin):
                self.on_comment_failed(comment.trace_id,'覆盖层提交失败',location)
        else:
            # Local buttons use the same paint acknowledgement as AI comments.
            # They never enter the runtime's AI latency ledger or memory budget.
            trace_id = 'local-' + uuid4().hex
            self.pending_local[trace_id] = (comment, time.monotonic() + 3)
            self.panel.update_status({'test_overlay': '测试弹幕等待绘制确认…'})
            if not self.overlay.add_comment(text, trace_id=trace_id, scene_revision=None, origin=origin):
                self.on_comment_failed(trace_id, 'submission_failed', self.overlay.location_status())

    def on_comment_visible(self, trace_id, visible_at, location):
        companion = getattr(self, "pending_companion", {}).pop(trace_id, None)
        if companion is not None:
            comment, deadline = companion
            floor = self.companion_floor
            if visible_at >= deadline:
                floor.failed(trace_id, visible_at)
            elif floor.visible(trace_id, visible_at):
                text = comment.text if comment.text.startswith("【陪聊】") else "【陪聊】" + comment.text
                self.panel.append_comment(text, comment.style, False)
            self.panel.update_status({"companion_shown": floor.shown_count, "companion_status": floor.reason})
            return
        local = self.pending_local.pop(trace_id, None)
        if local is not None:
            comment, deadline = local
            if visible_at >= deadline:
                self._local_comment_failed('paint_timeout', location)
                return
            if comment is not None:
                self.panel.append_comment(comment.text, comment.style, comment.simulated)
            self.panel.update_status({'test_overlay': '测试弹幕已绘制 · ' + str(location.get('target_monitor', '当前屏幕'))})
            return
        pending = self.pending_ui.pop(trace_id, None)
        if pending:
            comment, generation = pending
            if self._scene_comment_stale(comment):
                current = self._current_scene_revision()
                if hasattr(self.overlay, "invalidate_ai_scene"):
                    self.overlay.invalidate_ai_scene(current)
                self.runtime.send('comment_failed', {'trace_id': trace_id, 'reason': '场景已失效', 'location': location})
                return
            if generation != self.runtime.generation or visible_at >= comment.expires_at:
                self.runtime.send('comment_failed',{'trace_id':trace_id,'reason':'输出过期','location':location})
                return
            self.panel.append_comment(comment.text, comment.style, comment.simulated)
            self.runtime.send('comment_visible',{'trace_id':trace_id,'at':visible_at,'location':location})

    def on_comment_failed(self, trace_id, reason, location):
        if getattr(self, "pending_companion", {}).pop(trace_id, None) is not None:
            floor = self.companion_floor
            floor.failed(trace_id, time.monotonic())
            self.panel.update_status({"companion_shown": floor.shown_count, "companion_status": floor.reason})
            return
        if self.pending_local.pop(trace_id, None) is not None:
            self._local_comment_failed(reason, location)
            return
        if self.pending_ui.pop(trace_id, None) is not None:
            self.runtime.send('comment_failed',{'trace_id':trace_id,'reason':reason,'location':location})

    def _local_comment_failed(self, reason, location):
        descriptions = {'paused': '滚动已暂停，请先继续滚动',
                        'disabled': '弹幕已关闭，请勾选显示弹幕',
                        'lanes_full': '弹幕轨道已满，请稍后再试',
                        'placement_failed': location.get('reason') or '覆盖层定位失败',
                        'monitor_changed': '显示器切换清除了待显示弹幕，请重试',
                        'paint_timeout': '3秒内未收到绘制确认，请检查弹幕显示器和窗口状态'}
        message = '测试弹幕未显示：' + descriptions.get(reason, str(reason))
        log.warning('%s; location=%s', message, location)
        self.panel.update_status({'test_overlay': message, 'error': message})

    def update_streaming_feedback(self):
        if self.config.remote_streaming:
            if self.overlay.native_status.get('streaming_visible'):
                message = 'UU串流可见模式已开启 · AI仅允许指定窗口WGC捕获'
                self.panel.update_status({'test_overlay': message})
            else:
                message = 'UU可见模式启用失败：Windows未确认解除截图排除，请查看日志'
                self.panel.update_status({'test_overlay': message, 'error': message})
        else:
            self.panel.update_status({'test_overlay': '本机显示模式 · 开启截图排除后，UU可能看不到弹幕'})

    def simulate(self, event_type: str) -> None:
        event_type = event_type if event_type in SIMULATIONS else "EXPLORING"
        style = {"PLAYER_DEATH": "encourage", "BOSS_DEFEATED": "praise", "PLAYER_HIT": "hint"}.get(event_type, "normal")
        self.display_comment(Comment(text=SIMULATIONS[event_type], style=style,
                                     event_type=EventType(event_type), simulated=True, origin="simulation"))
        self.panel.update_status({"event": f"模拟事件：{event_type} · 不写入真实历史"})

    def start_demo(self) -> None:
        self._cancel_companion()
        self.runtime.invalidate_capture()
        self.runtime.send("stop_capture")
        self.demo_timer.start()
        self.demo_tick()

    def demo_tick(self) -> None:
        events = list(SIMULATIONS)
        self.simulate(events[self.demo_index % len(events)])
        self.demo_index += 1

    def shutdown(self) -> None:
        self._cancel_companion()
        self.demo_timer.stop()
        self.poll_timer.stop()
        self.save_timer.stop()
        self.persist_settings()
        self.runtime.shutdown()
        self.overlay.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ShadowCommentator · 本地 AI 弹幕陪玩")
    parser.add_argument("--demo", action="store_true", help="不截图，播放明确标记的覆盖层测试事件")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[2] / "data")
    parser.add_argument("--smoke-seconds", type=float, default=0, help="自动退出，用于 GUI 启动检查")
    parser.add_argument("--screenshot", type=Path, help="显式保存面板截图（不会保存游戏截图）")
    args = parser.parse_args(argv)
    setup_logging(args.data_dir)
    application = QApplication.instance() or QApplication(sys.argv[:1])
    application.setApplicationName("ShadowCommentator")
    application.setOrganizationName("ShadowCommentator")
    application.setFont(QFont("Microsoft YaHei UI", 10))
    controller = ApplicationController(application, args.data_dir)
    if args.demo:
        QTimer.singleShot(700, controller.start_demo)
    if args.screenshot:
        def save_panel():
            args.screenshot.parent.mkdir(parents=True, exist_ok=True)
            controller.panel.grab().save(str(args.screenshot))
        QTimer.singleShot(1800, save_panel)
    if args.smoke_seconds > 0:
        QTimer.singleShot(int(args.smoke_seconds * 1000), application.quit)
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
