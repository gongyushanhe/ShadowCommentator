"""后台调度器。GUI 不执行 HTTP、截图或 GPU 查询。"""
from __future__ import annotations

import asyncio
from collections import deque
import csv
from dataclasses import replace
import json
import logging
from pathlib import Path
import queue
import threading
import time
import uuid

from PySide6.QtCore import QObject, Signal

from shadowcommentator.capture import CaptureManager, enumerate_windows
from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType, Comment
from shadowcommentator.app.diagnostics import LatencyLedger
from shadowcommentator.app.realtime import RealtimeScheduler
from shadowcommentator.app.freshness import VisualRevisionDetector, describe_source
from shadowcommentator.events import GameEventDetector
from shadowcommentator.knowledge import GameKnowledgeBase
from shadowcommentator.memory import MemoryManager
from shadowcommentator.performance import PerformanceGovernor
from shadowcommentator.personality import PersonalityEngine
from shadowcommentator.vision import LocalVisionEngine
from shadowcommentator.vision.engine import VisionError
from shadowcommentator.app.cloud_usage import CloudUsage, CloudUsageError

log = logging.getLogger(__name__)


def _is_request_timeout(exc):
    # DeepSeek wraps the total deadline as a VisionError with this stable message.
    return (isinstance(exc, TimeoutError) or 'Timeout' in str(exc)
            or (isinstance(exc, VisionError) and str(exc).startswith('DeepSeek 请求达到总时限')))


class RuntimeSignals(QObject):
    status = Signal(dict)
    comment = Signal(object)
    windows = Signal(object)
    scene_invalidated = Signal(int)


class Runtime:
    def __init__(self, config: AppConfig, data_dir: Path, signals: RuntimeSignals):
        self.config = config
        self.queued_config = config.model_copy(deep=True)
        self.measurement_id = uuid.uuid4().hex
        self.data_dir = data_dir
        self.signals = signals
        self.commands: queue.SimpleQueue = queue.SimpleQueue()
        self.closed = threading.Event()
        self.generation = 0
        self.capture_epoch = 0
        self.capture_requested = threading.Event()
        self.lifecycle_lock = threading.RLock()
        self.capture: CaptureManager | None = None
        self.active_count = 0
        self.overlay_paused = False
        self.thread = threading.Thread(target=self._run, name="local-ai-runtime", daemon=True)
        self.short_memory: deque[str] = deque(maxlen=6)
        self.recent_comments: deque[str] = deque(maxlen=12)
        self.calls: deque[float] = deque()
        self.last_inference = 0.0
        self.last_observation = 0.0
        self.last_generation = 0.0
        self.inference_phase = "idle"
        self.last_frame_age = 0.0
        self.analysis_frame_captured_at = None
        self.dropped_results = 0
        self.model_ready = False
        self.current_event = None
        self.last_start = -1e9
        self.analysis_task: asyncio.Task | None = None
        self.scheduler = RealtimeScheduler()
        self.ledger = None
        self.pending_comments = {}
        self.why_silent = '等待有效画面'
        self.cooldown_remaining = 0.0
        self.last_analysis_finished = float('-inf')
        self.overlay_snapshot = {}
        self.candidate_queue = deque()
        self.next_candidate_at = 0.0
        self.shortfall_reason = '等待覆盖层状态'
        self.latest_gpu_stats = {}
        self.scene_revision = 0
        self.visual_revision_detector = VisualRevisionDetector()
        self.cloud_authorized = False
        self.cloud_key = ''
        self.cloud_usage = CloudUsage(data_dir)
        self.cloud_paused_reason = '本次会话尚未授权云端上传'
        # One identity per captured frame, scoped to the current cloud observation.
        # Only time-expiry counts; cancellation, replacement and scene change do not.
        self._cloud_expiry_session = uuid.uuid4().hex
        self._cloud_expired_frames = set()

    def start(self) -> None:
        self.thread.start()

    def automatic_status(self, stats: dict) -> dict:
        """Report whether automatic AI can run, separately from service connectivity."""
        if self.config.benchmark_mode == 'overlay':
            state, reason = '仅弹幕模式', 'B模式不运行本地AI'
        elif not self.capture or not self.capture.running:
            state, reason = '未开始观察', '尚未采集真实游戏画面'
        elif not self.config.enabled:
            state, reason = '自动评论已关闭', '请勾选显示弹幕'
        elif self.config.density == 0:
            state, reason = '自动评论已关闭', '弹幕密度为0，请提高密度后继续观察'
        elif self.overlay_paused:
            state, reason = '自动弹幕已暂停', '请继续滚动'
        elif not self.model_ready:
            if self.config.ai_mode == 'deepseek':
                state, reason = '云端未就绪', self.cloud_paused_reason or '等待 DeepSeek 客户端准备'
            else:
                state, reason = '等待模型连接', 'Ollama服务或所选模型尚未就绪'
        elif not self.governor.allow_inference and self.inference_phase == 'idle':
            state = '已暂停 · 性能保护'
            reason = str(stats.get('reason') or '性能保护阻止新推理')
            used = stats.get('vram_used_gb')
            if used is not None:
                reason += f'；当前显存 {used:.1f} GiB'
        elif self.inference_phase != 'idle':
            state, reason = '正在推理', '当前推理完成后仍需检查有效期、事实和冷却'
        else:
            state = '自动观察中'
            reason = ('保护已解除，等待下一张有效游戏画面'
                      if self.why_silent == '性能保护' else self.why_silent)
        return {'ai_state': state, 'why_silent': reason}

    def _make_vision(self):
        if self.config.ai_mode == 'deepseek':
            from shadowcommentator.vision.deepseek import DeepSeekVisionProvider
            engine = DeepSeekVisionProvider(self.config, api_key=self.cloud_key,
                streaming=self.config.cloud_streaming, image_long_edge=self.config.cloud_image_long_edge)
        else:
            engine = LocalVisionEngine(self.config)
        # Count actual /api/chat attempts, not decisions returning empty without HTTP.
        engine.on_request = self.calls.append
        return engine

    def _cloud_metrics(self):
        from shadowcommentator.app.diagnostics import distribution
        records = [r for r in self.ledger.records if r.get('model') == 'deepseek-flash'
                   and r.get('measurement_id') == self.measurement_id]
        displayed = [r for r in records if r.get('displayed') and r.get('end_to_end_seconds') is not None]
        real = [r['end_to_end_seconds'] for r in displayed if r.get('sample_kind') == 'real_game']
        lat = distribution(real)
        if lat['count'] < 30:
            lat['p95'] = None
        model = distribution([r['model_seconds'] for r in records if r.get('model_seconds') is not None])
        return lat, model, displayed[-1]['end_to_end_seconds'] if displayed else None

    def _cloud_diagnostic_counts(self):
        records = [r for r in self.ledger.records if r.get('model') == 'deepseek-flash'
                   and r.get('measurement_id') == self.measurement_id]
        with self.lifecycle_lock:
            expired = len(self._cloud_expired_frames)
        return (sum('超时' in str(r.get('reason', '')) for r in records), expired)

    def _new_cloud_expiry_session(self):
        with self.lifecycle_lock:
            self._cloud_expiry_session = uuid.uuid4().hex
            self._cloud_expired_frames.clear()

    def _count_cloud_expiry(self, frame_key, session):
        with self.lifecycle_lock:
            if session == self._cloud_expiry_session:
                self._cloud_expired_frames.add(frame_key)

    def _count_cloud_frame_expiry(self, frame, session, epoch, generation, capture):
        with self.lifecycle_lock:
            if (generation == self.generation and epoch == self.capture_epoch
                    and capture is self.capture and capture.running
                    and time.monotonic() - frame.captured_at >= self.config.frame_max_age):
                self._count_cloud_expiry((epoch, frame.sequence, frame.captured_at), session)

    def send(self, action: str, payload: dict | None = None) -> None:
        payload = dict(payload or {})
        if action == "start_capture":
            with self.lifecycle_lock:
                self._new_cloud_expiry_session()
                self.scheduler.clear()
                self.capture_requested.set()
                payload["_capture_epoch"] = self.capture_epoch
        elif action == "stop_capture":
            self._new_cloud_expiry_session()
            self.invalidate_capture()
        elif action == "settings_changed":
            desired = AppConfig.model_validate(payload)
            if desired.ai_mode != self.queued_config.ai_mode:
                self._new_cloud_expiry_session()
                self.model_ready = False
                self.cloud_authorized = False
                self.cloud_key = ''
            if desired.ollama_url != self.queued_config.ollama_url:
                self.model_ready = False
            capture_keys = ("ai_mode", "model", "target_hwnd", "monitor_index", "roi", "capture_backend", "benchmark_mode", "capture_exclusion_verified", "remote_streaming", "vision_long_edge")
            capture_policy_changed = any(getattr(self.queued_config, key) != getattr(desired, key) for key in capture_keys)
            cloud_size_changed = (desired.ai_mode == self.queued_config.ai_mode == 'deepseek'
                                  and desired.cloud_image_long_edge != self.queued_config.cloud_image_long_edge)
            restart_cloud_capture = cloud_size_changed and not capture_policy_changed and self.capture_requested.is_set()
            if capture_policy_changed or cloud_size_changed:
                # Apply cancellation once at enqueue time: later starts get the NEW epoch.
                self.invalidate_capture()
                if restart_cloud_capture:
                    with self.lifecycle_lock:
                        self.capture_requested.set()
                        payload['_restart_capture_epoch'] = self.capture_epoch
            else:
                self.invalidate_results()
            self.queued_config = desired
            self.scheduler.clear()
        elif action in ("reset_memory", "import_knowledge"):
            self.invalidate_results()
        elif action in ('cloud_enable', 'cloud_disable'):
            self._new_cloud_expiry_session()
            self.invalidate_results()
            self.scheduler.clear()
            if action == 'cloud_disable':
                self.cloud_authorized = False
        self.commands.put((action, payload))

    def invalidate_results(self) -> None:
        with self.lifecycle_lock:
            self.generation += 1
            self._discard_batch('输出过期（配置已变更）')
            self._discard_pending('输出过期（配置已变更）')

    def invalidate_capture(self) -> None:
        # Stop returns only once the provider cannot begin another grab.
        with self.lifecycle_lock:
            self.generation += 1
            self.capture_epoch += 1
            self.capture_requested.clear()
            self.scheduler.clear()
            self._discard_batch('输出过期（观察已停止或变更）')
            self._discard_pending('输出过期（观察已停止或变更）')
            capture = self.capture
            if capture is not None:
                capture.stop()

    def shutdown(self) -> None:
        self.invalidate_capture()
        self.closed.set()
        self.thread.join(timeout=4)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception:
            log.exception("后台服务退出")
            self.signals.status.emit({"capture": "后台服务错误，查看本地日志；弹幕窗口仍可用"})

    async def _cancel_analysis(self) -> None:
        if self.analysis_task is not None:
            self.analysis_task.cancel()
            await asyncio.gather(self.analysis_task, return_exceptions=True)
            self.analysis_task = None
        self._discard_batch('输出过期（分析已取消）')

    async def _check_model(self) -> None:
        engine = self.vision
        checked_key = (self.config.ai_mode, self.config.ollama_url, self.config.model)
        def current():
            return engine is self.vision and checked_key == (self.queued_config.ai_mode, self.queued_config.ollama_url, self.queued_config.model)
        try:
            result = await engine.check()
            if not current():
                return
            self.model_ready = bool(result.get("ok", False))
            self.signals.status.emit({"model": result.get("message", str(result)),
                                      "installed_models": result.get("models", [])})
        except Exception as exc:
            if not current():
                return
            self.model_ready = False
            self.signals.status.emit({"model": f"Ollama 不可用：{exc}"})

    async def _command(self, action: str, payload: dict) -> None:
        if action == "start_capture":
            await self._cancel_analysis()
            if self.config.benchmark_mode == "overlay":
                self.signals.status.emit({"capture": "B 模式：仅弹幕，捕获和推理关闭", "capturing": False})
                return
            if self.config.ai_mode == 'deepseek' and not self.config.target_hwnd:
                self.capture_requested.clear()
                self.signals.status.emit({'capture':'云端模式必须选择游戏窗口，禁止桌面捕获', 'capturing':False})
                return
            with self.lifecycle_lock:
                if (payload.get("_capture_epoch") != self.capture_epoch
                        or not self.capture_requested.is_set()):
                    return
                self.generation += 1
                self._discard_batch('输出过期（重新开始观察）')
                if self.capture:
                    self.capture.stop()
                self.detector = GameEventDetector()
                self.visual_revision_detector = VisualRevisionDetector()
                if self.config.target_visible>0:
                    self._advance_scene('观察会话重新开始')
                self.current_event = None
                self.short_memory.clear()
                capture_config = self.config.model_copy(update={
                    'input_width':max(self.config.input_width,self.config.vision_long_edge,
                                      self.config.cloud_image_long_edge if self.config.ai_mode == 'deepseek' else 0),
                    'input_height':max(self.config.input_height,self.config.vision_long_edge,
                                       self.config.cloud_image_long_edge if self.config.ai_mode == 'deepseek' else 0),
                    **({'capture_backend':'wgc'} if self.config.ai_mode == 'deepseek' else {})})
                self.capture = CaptureManager(capture_config)
                self.capture.start()
                self.last_start = -1e9
            await self._check_model()
        elif action == "stop_capture":
            await self._cancel_analysis()
            self.signals.status.emit({"capture": "已停止采集", "capturing": False, "event": "观察已停止"})
        elif action == "settings_changed":
            await self._cancel_analysis()
            old = self.config
            self.config = AppConfig.model_validate(payload)
            if old.benchmark_mode != self.config.benchmark_mode or old.ai_mode != self.config.ai_mode:
                self.measurement_id = uuid.uuid4().hex
                self.calls.clear()
                self.last_inference = self.last_observation = self.last_generation = 0.0
            self.director.config = self.config
            self.personality = PersonalityEngine(self.config)
            model_changed = old.model != self.config.model
            address_changed = old.ollama_url != self.config.ollama_url
            capture_changed = any(getattr(old, key, None) != getattr(self.config, key, None)
                                  for key in ("target_hwnd", "monitor_index", "roi", "capture_backend", "benchmark_mode", "capture_exclusion_verified", "remote_streaming"))
            if model_changed or capture_changed:
                self.detector = GameEventDetector()
                self.current_event = None
            if (old.target_visible>0 or self.config.target_visible>0) and (model_changed or capture_changed or
                    (old.target_visible>0)!=(self.config.target_visible>0)):
                self._advance_scene('观察目标或实时模式已变更')
                self.visual_revision_detector=VisualRevisionDetector()
            mode_changed = old.ai_mode != self.config.ai_mode
            previous_vision = getattr(self, 'vision', None)
            if mode_changed or model_changed or address_changed:
                if hasattr(previous_vision, 'aclose'):
                    await previous_vision.aclose()
                self.vision = self._make_vision()
            elif self.config.ai_mode == 'deepseek':
                self.vision.config = self.config.model_copy(deep=True)
                self.vision.streaming = self.config.cloud_streaming
                self.vision.image_long_edge = self.config.cloud_image_long_edge
            else:
                self.vision = self._make_vision()
            self.governor.config = self.config
            if model_changed or address_changed or mode_changed:
                self.model_ready = False
                await self._check_model()
            if '_restart_capture_epoch' in payload:
                await self._command('start_capture', {'_capture_epoch':payload['_restart_capture_epoch']})
        elif action == 'cloud_enable':
            await self._cancel_analysis()
            key = str(payload.pop('api_key', '')).strip()
            if self.config.ai_mode != 'deepseek' or not key:
                self.cloud_authorized = False
                self.signals.status.emit({'cloud_status':'请选择云端模式并输入 API Key'})
                return
            self.cloud_key = key
            self.vision.set_api_key(key)
            self.cloud_authorized = True
            self.cloud_paused_reason = ''
            await self._check_model()
            self.signals.status.emit({'cloud_status':'已授权本会话；客户端已准备' if self.model_ready else '客户端预热失败'})
        elif action == 'cloud_disable':
            await self._cancel_analysis()
            self.cloud_authorized = False
            self.cloud_key = ''
            self.cloud_paused_reason = '用户暂停云端请求'
            if self.config.ai_mode == 'deepseek':
                self.vision.set_api_key('')
            self.model_ready = False
            self.signals.status.emit({'cloud_status':self.cloud_paused_reason})
        elif action == "check_model":
            await self._check_model()
        elif action == "comment_submitted":
            pending = self.pending_comments.get(payload['trace_id'])
            if pending:
                pending[1]['t5'] = payload['at']
                if pending[1].get('model') == 'deepseek-flash':
                    pending[1]['cloud_t6'] = payload['at']
        elif action == "comment_visible":
            pending = self.pending_comments.pop(payload['trace_id'], None)
            if pending:
                comment, trace = pending
                if trace.get('model') == 'deepseek-flash':
                    trace['cloud_t7'] = payload['at']
                if comment.scene_revision is not None and comment.scene_revision!=self.scene_revision:
                    self.ledger.finish(trace,'场景已失效（迟到绘制回执）')
                elif trace['generation'] != self.generation or payload['at'] >= comment.expires_at:
                    if trace['generation'] == self.generation and payload['at'] >= comment.expires_at and trace.get('cloud_frame_key') is not None:
                        self._count_cloud_expiry(trace['cloud_frame_key'], trace.get('cloud_expiry_session'))
                    self.ledger.finish(trace, '输出过期')
                elif self.ledger.finish(trace, '实际显示', shown_at=payload['at'], location=payload.get('location')):
                    if trace.get('displayed'):
                        self.director.commit(comment, payload['at'])
                        self.memory.record_comment(comment)
                        self.recent_comments.append(comment.text)
                        self.why_silent = '已实际显示，等待下一次有意义事件'
                    else:
                        self.why_silent = trace['reason']
        elif action == "comment_failed":
            pending = self.pending_comments.pop(payload['trace_id'], None)
            if pending:
                comment, trace = pending
                if (trace.get('cloud_frame_key') is not None and trace['generation'] == self.generation
                        and (comment.scene_revision is None or comment.scene_revision == self.scene_revision)
                        and payload.get('reason') == '输出过期' and time.monotonic() >= comment.expires_at):
                    self._count_cloud_expiry(trace['cloud_frame_key'], trace.get('cloud_expiry_session'))
                self.why_silent = payload.get('reason', '覆盖层提交失败')
                self.ledger.finish(pending[1], self.why_silent, location=payload.get('location'))
        elif action == "refresh_targets":
            self.signals.windows.emit(enumerate_windows())
        elif action == "reset_memory":
            await self._cancel_analysis()
            self.memory.reset()
            self.short_memory.clear()
            self.recent_comments.clear()
            self.signals.status.emit({"event": "本地玩家记忆已重置"})
        elif action == "import_knowledge":
            count = self.knowledge.import_file(Path(payload["path"]))
            self.signals.status.emit({"event": f"本地知识导入完成：{count}"})

    def _interval(self) -> float:
        scene_interval = 8.0
        if self.current_event:
            scene_interval = {EventType.COMBAT: 4.0, EventType.PLAYER_HIT: 4.0,
                              EventType.BOSS_FIGHT: 3.0, EventType.MENU: 20.0,
                              EventType.LOADING: 20.0}.get(self.current_event.type, 8.0)
        return max(1.0, scene_interval * self.config.analysis_interval / 8.0) * self.governor.interval_multiplier

    def _valid(self, generation: int, frame) -> bool:
        return (not self.closed.is_set() and generation == self.generation
                and self.capture is not None and self.capture.running
                and time.monotonic() - frame.captured_at < self.config.frame_max_age)

    def inference_ready(self, now):
        # A start-to-start gap alone does not throttle a slow, continuously busy model.
        rest = self.config.realtime_min_interval * max(0, self.governor.interval_multiplier-1)
        return now >= self.last_analysis_finished + rest

    def _batch_valid(self,generation,frame,revision):
        return (self._valid(generation,frame) and revision==self.scene_revision
                and time.monotonic()-frame.captured_at<min(8,self.config.frame_max_age,self.config.comment_ttl))

    def _advance_scene(self, reason):
        with self.lifecycle_lock:
            self.scene_revision+=1
            self._discard_batch('场景已失效（'+reason+'）')
            self._discard_pending('场景已失效（'+reason+'）')
            self.scheduler.clear(reset_timing=True)
            self._trigger_evidence_at=None
            self.detector=GameEventDetector()
            self.current_event=None
            self.short_memory.clear()
            self.why_silent='持续画面大变，等待新画面分析'
            self.shortfall_reason=self.why_silent
            log.info('AI scene revision advanced: revision=%s reason=%s', self.scene_revision, reason)
            signal=getattr(self.signals,'scene_invalidated',None)
            if signal is not None:
                signal.emit(self.scene_revision)

    def _offer_frame(self,frame):
        if self.config.target_visible>0 or self.config.ai_mode == 'deepseek':
            change=self.visual_revision_detector.update(frame)
            if change['changed']:
                self._advance_scene(change['reason'])
        self.scheduler.offer(frame,self.detector.inspect_frame(frame))

    def _discard_batch(self, reason):
        queue = getattr(self, 'candidate_queue', None)
        while queue:
            _, trace, _, _ = queue.popleft()
            if self.ledger is not None:
                self.ledger.finish(trace, reason)

    def _discard_pending(self, reason):
        for trace_id, (_, trace) in list(self.pending_comments.items()):
            if self.pending_comments.pop(trace_id,None) is not None and self.ledger is not None:
                self.ledger.finish(trace,reason)

    def _target_snapshot(self, now):
        snapshot = dict(getattr(self, 'overlay_snapshot', {}) or {})
        valid = bool(snapshot) and 0 <= now-snapshot.get('measured_at',float('-inf')) <= 2
        return snapshot, valid

    @staticmethod
    def _ai_occupancy(snapshot, key):
        counts=snapshot.get(key+'_by_origin')
        return int(counts.get('ai',0)) if isinstance(counts,dict) else int(snapshot.get(key,0))

    def _batch_demand(self, now):
        target = self.config.target_visible
        if target <= 0:
            return 0
        if not self.capture or not self.capture.running or not self.config.enabled or not self.config.density or self.overlay_paused:
            return 0
        snapshot, valid = self._target_snapshot(now)
        if not valid:
            self.shortfall_reason = '等待覆盖层实时可见数量'
            return 0
        capacity = min(self.config.max_comments,int(snapshot.get('capacity',self.config.max_comments)))
        effective = min(target,capacity)
        if capacity < target:
            self.shortfall_reason = f'显示上限{capacity}低于目标{target}'
        if self.candidate_queue or self.pending_comments:
            return 0
        total_active = int(snapshot.get('active',0))
        active = self._ai_occupancy(snapshot,'active')
        if active < effective:
            return max(0,min(2,effective+2-active,capacity-total_active))
        eta = snapshot.get('ai_next_exit_seconds',snapshot.get('next_exit_seconds'))
        lead = min(10,max(2,self.last_inference+1.0))
        if eta is not None and eta <= lead and active < min(capacity,effective+2):
            return max(0,min(2,effective+2-active,capacity-total_active))
        self.shortfall_reason = '目标已满足，等待下一条离场'
        return 0

    def _batch_status(self, stats, now):
        snapshot, valid = self._target_snapshot(now)
        visible = self._ai_occupancy(snapshot,'visible') if valid else 0
        reason = self.shortfall_reason
        if self.config.target_visible <= 0:
            reason = '原节奏模式'
        elif not self.capture or not self.capture.running:
            reason = '尚未开始观察'
        elif not self.config.enabled or not self.config.density or self.overlay_paused:
            reason = '自动弹幕已关闭或暂停'
        elif not self.model_ready:
            reason = '模型尚未连接'
        elif not self.governor.allow_inference:
            reason = str(stats.get('reason') or '性能保护')
        elif visible >= self.config.target_visible:
            reason = '目标已满足'
        elif self.inference_phase != 'idle':
            reason = '正在推理补充新内容'
        elif self.candidate_queue:
            reason = '新候选正在错峰入场'
        elif self.pending_comments:
            reason = '等待绘制确认'
        elif self.why_silent not in ('性能保护','等待有效画面'):
            reason = self.why_silent
        elif self.why_silent=='性能保护':
            reason = '保护已解除，等待新候选'
        capacity=min(self.config.max_comments,int(snapshot.get('capacity',self.config.max_comments))) if valid else self.config.max_comments
        if self.config.target_visible>capacity and f'显示上限{capacity}' not in reason:
            reason=f'显示上限{capacity}低于目标{self.config.target_visible}；'+reason
        self.shortfall_reason=reason
        return {'target_visible':self.config.target_visible,'visible_now':visible,
                'queued_comments':len(self.candidate_queue),'shortfall_reason':reason}

    def _drain_batch(self, now):
        with self.lifecycle_lock:
            while self.candidate_queue:
                comment, trace, event, generation = self.candidate_queue[0]
                if comment.scene_revision is not None and comment.scene_revision!=self.scene_revision:
                    self.candidate_queue.popleft()
                    self.ledger.finish(trace,'场景已失效（候选等待入场）')
                    continue
                if generation != self.generation or now >= comment.expires_at:
                    self.candidate_queue.popleft()
                    self.ledger.finish(trace,'输出过期（候选等待入场）')
                    continue
                if not self.capture or not self.capture.running:
                    self._discard_batch('输出过期（观察已停止）')
                    return
                if self.overlay_paused or not self.config.enabled or self.config.density==0:
                    self._discard_batch('自动弹幕已关闭或暂停')
                    return
                if self.pending_comments or now < self.next_candidate_at:
                    return
                snapshot, valid = self._target_snapshot(now)
                if not valid:
                    self.shortfall_reason='等待覆盖层实时可见数量'
                    return
                capacity=min(self.config.max_comments,int(snapshot.get('capacity',self.config.max_comments)))
                high_water=min(capacity,self.config.target_visible+2)
                active=int(snapshot.get('active',0))
                if active>=capacity or self._ai_occupancy(snapshot,'active')>=high_water:
                    self.shortfall_reason='目标已满足，候选等待空位'
                    return
                decision=self.director.decide(comment,active,event=event,allow_unknown=True,grounded=True)
                self.why_silent=decision['reason']
                self.cooldown_remaining=decision['cooldown_remaining']
                if not decision['accepted']:
                    trace['t4']=time.monotonic()
                    if decision['reason']=='冷却中':
                        return
                    self.candidate_queue.popleft()
                    self.ledger.finish(trace,decision['reason'])
                    continue
                self.candidate_queue.popleft()
                trace['t4']=time.monotonic()
                self.pending_comments[comment.trace_id]=(comment,trace)
                self.next_candidate_at=now+1.0
                self.signals.comment.emit((generation,comment))
                return

    @staticmethod
    def _critical_fact_matches(kind, fact):
        text=fact.casefold()
        if any(word in text for word in ('没有','未见','不确定','疑似','可能','尚未','并未','未出现','未击败','no death','no victory','not defeated')):
            return False
        words=('死亡','重试','复活','you died','death','retry') if kind==EventType.PLAYER_DEATH else ('胜利','击败','victory','defeated','you win')
        matches=any(word in text for word in words)
        if kind==EventType.BOSS_DEFEATED:
            matches=matches and any(word in text for word in ('文字','字样','提示','结算','屏幕显示','画面显示','text','screen','banner','message'))
        return matches

    async def _analyze_batch(self, frame, generation, scene_revision=None):
        """One semantic observation; independent bounded candidate display traces."""
        parent=self.ledger.begin(frame,generation,evidence_at=getattr(self,'_trigger_evidence_at',None),
            sample_kind='synthetic' if frame.simulated else self.config.latency_sample_kind,window=self.config.target_hwnd)
        revision=self.scene_revision if scene_revision is None else scene_revision
        parent.update(inference_id=parent['trace_id'],candidate_index=0,scene_revision=revision,
                      source_descriptor=describe_source(frame),
                      expires_at=frame.captured_at+min(8,self.config.frame_max_age,self.config.comment_ttl))
        traces=[parent]
        self.inference_phase='analyze_batch'
        self.why_silent='模型批量推理中'
        try:
            if not self._batch_valid(generation,frame,revision):
                self.ledger.finish(parent,'场景已失效' if revision!=self.scene_revision else '输出过期（8秒入场期限）')
                return
            if not self.governor.allow_inference:
                self.why_silent='性能保护'
                self.ledger.finish(parent,self.why_silent)
                return
            demand=self._batch_demand(time.monotonic())
            if demand<=0:
                self.ledger.finish(parent,'当前无需新增候选（容量或覆盖层状态）')
                return
            if hasattr(self.vision,'config'):
                edge_limit=getattr(self.governor,'vision_edge_limit',None)
                self.vision.config.vision_long_edge=min(self.config.vision_long_edge,edge_limit) if edge_limit else self.config.vision_long_edge
            result=await self.vision.analyze_batch(frame,context=self._combined_vision_context(),limit=demand)
            parent.update(t1=result.t1,t2=result.t2,json_parsed_at=result.t3,
                preprocess_seconds=result.preprocess_seconds,ollama_metrics=getattr(self.vision,'last_ollama_metrics',{}),
                candidate_rejections=list(getattr(self.vision,'last_candidate_rejections',[])),
                preprocess=getattr(self.vision,'last_preprocess',{}))
            self.last_inference=max(0,result.t2-result.t1)
            self.last_observation,self.last_generation=self.last_inference,0.0
            self.governor.record_inference(self.last_inference)
            candidates=tuple(result.candidates)[:2] if not result.parse_error else ()
            traces=[parent]+[self.ledger.fork_candidate(parent,index) for index in range(1,len(candidates))]
            for candidate,trace in zip(candidates,traces):
                self.ledger.generated(trace,candidate.text)
            if not self._batch_valid(generation,frame,revision):
                self.dropped_results+=1
                self.why_silent='场景已失效（旧画面推理结果）' if revision!=self.scene_revision else '输出过期（8秒入场期限）'
                for trace in traces:
                    self.ledger.finish(trace,self.why_silent)
                return
            if result.parse_error:
                parent['parse_error']=result.parse_error
                self.why_silent='模型输出解析失败'
                self.ledger.finish(parent,self.why_silent)
                return
            with self.lifecycle_lock:
                if not self._batch_valid(generation,frame,revision):
                    for trace in traces:
                        self.ledger.finish(trace,'场景已失效' if revision!=self.scene_revision else '输出过期（8秒入场期限）')
                    return
                parent['observation']=result.observation.model_dump(mode='json')
                observation=result.observation.model_copy(update={'boss_id':None})
                event=self.detector.update(observation,frame)
                parent['t3']=time.monotonic()
                if event is not None:
                    self.current_event=event
                    if event.confirmed:
                        self.short_memory.append(event.type.value)
                    # The epoch check and event write are atomic with GUI invalidation.
                    self.memory.record_event(event)
            if event is None:
                self.why_silent='没有值得评论的事件（重要事件已记录）'
                for trace in traces:
                    self.ledger.finish(trace,self.why_silent)
                return
            parent.update(event_confirmed=event.confirmed,semantic_evidence_at=event.first_evidence_at or frame.captured_at)
            for trace in traces[1:]:
                trace.update(observation=parent['observation'],t3=parent['t3'],event_confirmed=event.confirmed,
                             semantic_evidence_at=parent['semantic_evidence_at'])
            label='未识别明确事件（UNKNOWN）' if event.type==EventType.UNKNOWN else f'模型判断：{event.type.value}'
            if event.type==EventType.BOSS_DEFEATED and event.boss_id is None:
                label='模型判断：胜利提示，Boss身份未核实'
            self.signals.status.emit({'event':f'{label} · 模型自报置信度 {event.confidence:.0%}'})
            if not candidates:
                self.why_silent='无有效候选（未补写固定台词）'
                self.ledger.finish(parent,self.why_silent)
                return
            with self.lifecycle_lock:
                critical_queued=False
                for candidate,trace in zip(candidates,traces):
                    reason=None
                    reference=candidate.fact_index
                    if not self._batch_valid(generation,frame,revision):
                        reason='场景已失效' if revision!=self.scene_revision else '输出过期（8秒入场期限）'
                    elif isinstance(reference,bool) or not isinstance(reference,int) or not 0<=reference<len(observation.evidence):
                        reason='候选事实索引无效'
                    else:
                        fact=observation.evidence[reference]
                        if not fact.strip() or event.confidence<.35:
                            reason='置信度不足或没有当前事实'
                        elif event.type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED) and (not event.confirmed or not self._critical_fact_matches(event.type,fact)):
                            reason='重要事件候选未通过对应文字证据确认'
                        elif event.type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED) and critical_queued:
                            reason='同次重要事件只显示1条'
                        elif candidate.style=='knowledge':
                            reason='没有可靠知识资料'
                        elif len(self.candidate_queue)>=2:
                            reason='候选队列已满'
                    if reason:
                        trace['t4']=time.monotonic()
                        self.ledger.finish(trace,reason)
                        self.why_silent=reason
                        continue
                    candidate_event=replace(event,evidence=[fact],boss_id=None)
                    comment=Comment(candidate.text,candidate.style,event.type,time.monotonic(),
                        trace['expires_at'],frame.simulated,trace['trace_id'],CommentDirector.evidence_key_for([fact]),None if frame.simulated else revision)
                    self.candidate_queue.append((comment,trace,candidate_event,generation))
                    if event.type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED):
                        critical_queued=True
                if self.candidate_queue:
                    self.why_silent='新候选正在错峰入场'
                    self.shortfall_reason=self.why_silent
            # Completed results need no additional GPU work: allow their safe display
            # even if the next inference is now blocked by the VRAM governor.
            self._drain_batch(time.monotonic())
        except asyncio.CancelledError:
            for trace in traces:
                self.ledger.finish(trace,'输出过期（分析已取消）')
            raise
        except Exception as exc:
            timing=getattr(self.vision,'last_timings',{})
            parent.update(t1=timing.get('t1'),t2=timing.get('t2'),error=str(exc)[:300])
            self.why_silent='模型请求超时' if _is_request_timeout(exc) else '模型请求失败'
            owned={trace['trace_id'] for trace in traces}
            with self.lifecycle_lock:
                self.candidate_queue=deque(item for item in self.candidate_queue if item[1]['trace_id'] not in owned)
                for trace_id in owned:
                    self.pending_comments.pop(trace_id,None)
                for trace in traces:
                    self.ledger.finish(trace,self.why_silent)
            self.signals.status.emit({'why_silent':self.why_silent,'model':f'{self.why_silent}：{str(exc)[:150]}'})
            log.warning('批量分析失败：%s',exc)
        finally:
            self.inference_phase='idle'
            self.last_analysis_finished=time.monotonic()

    def _combined_vision_context(self) -> str:
        """Only preferences and whitelisted scalar history may enter frame analysis.

        Past model prose is not independent evidence: even a self-confident scene,
        boss name or commentary can otherwise reappear as a current observation.
        Keep the database intact and use only its explicit scalar death count.
        """
        context = {'preferences':{'personality':self.config.personality,'roast':self.config.roast}}
        try:
            history = json.loads(self.memory.context())
            count = history.get('confirmed_deaths') if isinstance(history,dict) else None
            if isinstance(count,int) and not isinstance(count,bool) and count>=0:
                context['history_counts']={'confirmed_deaths':count}
        except (ValueError,TypeError,AttributeError):
            pass
        return json.dumps(context,ensure_ascii=False,separators=(',',':'))

    async def _analyze(self, frame, generation: int, scene_revision=None, cloud_session=None, capture_epoch=None) -> None:
        # Keep original non-combined test doubles and integrations supported.
        if self.config.ai_mode != 'deepseek' and self.config.target_visible>0 and hasattr(self.vision,'analyze_batch'):
            return await self._analyze_batch(frame,generation,scene_revision=scene_revision)
        if not hasattr(self.vision, 'analyze'):
            return await self._analyze_legacy(frame, generation)
        trace = self.ledger.begin(frame, generation, evidence_at=getattr(self, '_trigger_evidence_at', None),
                                  sample_kind='synthetic' if frame.simulated else self.config.latency_sample_kind,
                                  window=self.config.target_hwnd)
        trace['measurement_id'] = self.measurement_id
        if self.config.ai_mode == 'deepseek':
            trace['model'] = 'deepseek-flash'
            trace['cloud_expiry_session'] = cloud_session if cloud_session is not None else self._cloud_expiry_session
            trace['cloud_frame_key'] = (capture_epoch if capture_epoch is not None else self.capture_epoch, frame.sequence, frame.captured_at)
        trace['expires_at'] = frame.captured_at + min(self.config.frame_max_age, self.config.comment_ttl)
        cloud_revision = (self.scene_revision if scene_revision is None else scene_revision) if self.config.ai_mode == 'deepseek' else None
        self.inference_phase = 'analyze'
        self.why_silent = '模型推理中'
        cloud_request_id = None
        cloud_engine = self.vision
        if self.config.ai_mode == 'deepseek':
            def cloud_request_started(at):
                nonlocal cloud_request_id
                def validate():
                    capture = self.capture
                    target = self.config.target_hwnd
                    if target:
                        from shadowcommentator.capture.manager import window_rect
                        window_rect(target)
                    if (not self.cloud_authorized or not self._valid(generation, frame)
                            or cloud_revision != self.scene_revision
                            or self.overlay_paused or not self.config.enabled or self.config.density == 0
                            or frame.simulated or frame.source != 'wgc-window'
                            or capture is None or capture.backend != 'wgc-window'
                            or not target or self.config.target_hwnd != target
                            or capture.config.target_hwnd != target
                            or capture.config.capture_backend != 'wgc'):
                        raise CloudUsageError('云端截图来源或授权已失效，已拒绝上传')
                validate()
                cloud_request_id = self.cloud_usage.reserve(self.config)
                validate()
                self.calls.append(at)
            cloud_engine.on_request = cloud_request_started
        try:
            if hasattr(self.vision, 'config'):
                limit = getattr(self.governor,'vision_edge_limit',None)
                self.vision.config.vision_long_edge = min(self.config.vision_long_edge,limit) if limit else self.config.vision_long_edge
                trace['input_long_edge_limit'] = self.vision.config.vision_long_edge
            # No independently verified current scene/boss selector exists in the
            # combined path. Do not query the KB using a previous model identity.
            # KB storage/import and the trusted legacy retrieval path stay intact.
            knowledge = ''
            context = self._combined_vision_context()
            result = await self.vision.analyze(frame, context=context)
            if cloud_request_id is not None:
                self.cloud_usage.finish(cloud_request_id, not bool(result.parse_error), getattr(cloud_engine, 'last_usage', None))
                cloud_request_id = None
            trace.update(t1=result.t1, t2=result.t2, json_parsed_at=result.t3,
                         preprocess_seconds=result.preprocess_seconds,
                         ollama_metrics=getattr(self.vision, 'last_ollama_metrics', {}))
            if self.config.ai_mode == 'deepseek':
                cloud_times = getattr(self.vision, 'last_stream_timings', {})
                trace.update(model='deepseek-flash', cloud_t0=frame.captured_at,
                             cloud_t1=getattr(self.vision, 'last_preprocess_finished', None),
                             cloud_t2=result.t1, cloud_t3=cloud_times.get('first_json'),
                             cloud_first_comment=cloud_times.get('first_comment'),
                             cloud_t4=result.t2, cloud_stream_timings=cloud_times)
            self.last_inference = max(0, result.t2-result.t1)
            self.last_observation = self.last_inference
            self.last_generation = 0.0  # Combined inference has no separable generation duration.
            self.governor.record_inference(self.last_inference)
            self.ledger.generated(trace, result.comment.text)
            if not self._valid(generation, frame) or (cloud_revision is not None and cloud_revision != self.scene_revision):
                if (cloud_revision is not None and cloud_revision == self.scene_revision and generation == self.generation
                        and self.capture is not None and self.capture.running and not self.closed.is_set()
                        and time.monotonic() - frame.captured_at >= self.config.frame_max_age):
                    self._count_cloud_expiry(trace['cloud_frame_key'], trace['cloud_expiry_session'])
                self.dropped_results += 1
                self.why_silent = '输出过期'
                self.ledger.finish(trace, self.why_silent)
                return
            if result.parse_error:
                self.why_silent = '模型输出解析失败'
                trace['parse_error'] = result.parse_error
                self.signals.status.emit({'event':'UNKNOWN · JSON解析失败', 'why_silent':self.why_silent})
                self.ledger.finish(trace, self.why_silent)
                return
            raw_observation = result.observation
            trace['observation'] = raw_observation.model_dump(mode='json')
            # Retain the untrusted raw output only in diagnostics. A model-provided
            # name is not independent identity verification, irrespective of score.
            observation = raw_observation.model_copy(update={'boss_id':None})
            event = self.detector.update(observation, frame)
            trace['t3'] = time.monotonic()
            if event is None:
                self.why_silent = '没有值得评论的事件（重要事件已记录）'
                self.ledger.finish(trace, self.why_silent)
                return
            self.current_event = event
            trace['semantic_evidence_at'] = event.first_evidence_at or frame.captured_at
            trace['event_confirmed'] = event.confirmed
            if event.confirmed:
                self.short_memory.append(event.type.value)
            event_label = '未识别明确事件（UNKNOWN）' if event.type==EventType.UNKNOWN else f'模型判断：{event.type.value}'
            if event.type==EventType.BOSS_DEFEATED and event.boss_id is None:
                event_label = '模型判断：胜利提示，Boss身份未核实'
            self.signals.status.emit({'event':f'{event_label} · 模型自报置信度 {event.confidence:.0%} · '+('已通过事件规则' if event.confirmed else '未确认'),
                                      'why_silent':'正在决策'})
            self.memory.record_event(event)  # Existing confirmed/0.8/UNKNOWN/simulation gates remain.
            evidence_key = CommentDirector.evidence_key_for(event.evidence) if not frame.simulated and event.confidence>=.35 else ''
            comment = Comment(result.comment.text, result.comment.style, event.type, time.monotonic(),
                              trace['expires_at'], frame.simulated, trace['trace_id'],evidence_key,
                              scene_revision=cloud_revision)
            if self.overlay_paused or not self.config.enabled:
                decision = {'accepted':False,'reason':'自动弹幕已暂停','cooldown_remaining':0}
            elif comment.style == 'knowledge' and not knowledge:
                decision = {'accepted':False,'reason':'没有可靠知识资料','cooldown_remaining':0}
            elif self.pending_comments:
                decision = {'accepted':False,'reason':'覆盖层等待确认','cooldown_remaining':0}
            elif not frame.simulated and (not event.evidence or event.confidence < .35):
                decision = {'accepted':False,'reason':'置信度不足','cooldown_remaining':0}
            else:
                grounded = bool(event.evidence) and event.confidence >= .35
                decision = self.director.decide(comment, self.active_count, event=event,
                                                allow_unknown=True, grounded=grounded)
            trace['t4'] = time.monotonic()
            if trace.get('model') == 'deepseek-flash':
                trace['cloud_t5'] = trace['t4']
            self.why_silent = decision['reason']
            self.cooldown_remaining = decision['cooldown_remaining']
            if not decision['accepted']:
                if (cloud_revision is not None and decision['reason'] == '输出过期'
                        and time.monotonic() >= comment.expires_at and generation == self.generation
                        and cloud_revision == self.scene_revision):
                    self._count_cloud_expiry(trace['cloud_frame_key'], trace['cloud_expiry_session'])
                self.ledger.finish(trace, self.why_silent)
                return
            if not self._valid(generation, frame) or (cloud_revision is not None and cloud_revision != self.scene_revision):
                if (cloud_revision is not None and cloud_revision == self.scene_revision and generation == self.generation
                        and self.capture is not None and self.capture.running and not self.closed.is_set()
                        and time.monotonic() - frame.captured_at >= self.config.frame_max_age):
                    self._count_cloud_expiry(trace['cloud_frame_key'], trace['cloud_expiry_session'])
                self.ledger.finish(trace, '输出过期')
                self.dropped_results += 1
                return
            self.pending_comments[comment.trace_id] = (comment, trace)
            self.why_silent = '等待覆盖层首次可见绘制'
            self.signals.comment.emit((generation, comment))
        except asyncio.CancelledError:
            self.ledger.finish(trace, '输出过期（观察停止或配置变更）')
            raise
        except Exception as exc:
            if (cloud_revision is not None and cloud_revision == self.scene_revision and generation == self.generation
                    and self.capture is not None and self.capture.running and not self.closed.is_set()
                    and time.monotonic() - frame.captured_at >= self.config.frame_max_age
                    and ('过期' in str(exc) or '截图来源或授权已失效' in str(exc))):
                self._count_cloud_expiry(trace['cloud_frame_key'], trace['cloud_expiry_session'])
            if self.config.ai_mode == 'deepseek':
                self.cloud_authorized = False
                self.cloud_paused_reason = '云端请求失败，已暂停；请检查后手动重新启用'
                self.signals.status.emit({'cloud_status':self.cloud_paused_reason})
            timing = getattr(self.vision, 'last_timings', {})
            trace.update(t1=timing.get('t1'),t2=timing.get('t2'))
            self.why_silent = '模型请求超时' if _is_request_timeout(exc) else '模型请求失败'
            trace['error'] = str(exc)[:300]
            self.ledger.finish(trace, self.why_silent)
            self.signals.status.emit({'model':f'{self.why_silent}：{str(exc)[:150]}','why_silent':self.why_silent})
            log.warning('实时分析失败: %s', exc)
        finally:
            if cloud_request_id is not None:
                try:
                    self.cloud_usage.finish(cloud_request_id, False, getattr(cloud_engine, 'last_usage', None))
                except CloudUsageError:
                    self.cloud_authorized = False
            self.inference_phase = 'idle'
            self.last_analysis_finished = time.monotonic()

    async def _analyze_legacy(self, frame, generation: int) -> None:
        started = time.monotonic()
        try:
            # Apply the governor to the actual model input, not only the status display.
            from dataclasses import replace
            import cv2
            width, height = self.governor.resolution
            source_height, source_width = frame.image.shape[:2]
            scale = min(1.0, width / source_width, height / source_height)
            if scale < 1:
                frame = replace(frame, image=cv2.resize(frame.image, (round(source_width * scale), round(source_height * scale)), interpolation=cv2.INTER_AREA))
            context = "最近观察（只作连续性参考）：\n" + "\n".join(self.short_memory)
            self.inference_phase = "observe"
            observation = await self.vision.observe(frame, context=context)
            self.last_inference = time.monotonic() - started
            self.last_observation = self.last_inference
            if hasattr(self.governor, "record_inference"):
                self.governor.record_inference(self.last_inference)
            if not self._valid(generation, frame):
                self.dropped_results += 1
                return
            event = self.detector.update(observation, frame)
            if event is None:
                return
            self.current_event = event
            self.short_memory.append(f"{event.type.value}: {getattr(observation, 'summary', '')[:220]}")
            self.signals.status.emit({"event": f"{event.type.value} · 置信度 {event.confidence:.0%} · "
                                      + ("已确认" if event.confirmed else "待确认")})
            self.memory.record_event(event)
            fps = {EventType.COMBAT: 5, EventType.BOSS_FIGHT: 10,
                   EventType.MENU: 1, EventType.LOADING: 1}.get(event.type, 2)
            if self.capture:
                self.capture.set_fps(fps)
            if (not event.confirmed or self.config.density == 0 or not self.config.enabled or self.overlay_paused
                    or event.type in (EventType.MENU, EventType.LOADING, EventType.UNKNOWN)):
                return
            if not self.governor.allow_inference:
                return
            knowledge = self.knowledge.format_context(event, spoilers=self.config.spoilers)
            memory = self.memory.context(event.scene, event.boss_id)
            persona = self.personality.prompt(event)
            prompt = (f"{persona}\n可靠知识：{knowledge[:1600]}\n真实历史：{memory[:900]}\n"
                      f"最近已发弹幕（避免重复）：{'；'.join(self.recent_comments)}\n"
                      f"近期观察：{'；'.join(self.short_memory)}\n"
                      "只对当前已确认信息发言。不确定时沉默。没有可靠知识时不要补写剧情、角色或Boss。"
                      + ("可以引用提供的知识。" if self.config.spoilers else
                         "禁止透露未在所给知识中出现的剧情、区域、Boss、攻略；禁止自行回忆游戏资料。")
                      + ("可给简短提示。" if self.config.hints else "不提供攻略或操作建议。"))
            if not self._valid(generation, frame):
                self.dropped_results += 1
                return
            self.inference_phase = "comment"
            comment_started = time.monotonic()
            comment = await self.vision.generate(event, context=prompt)
            self.last_generation = time.monotonic() - comment_started
            if (comment.style == "knowledge" and not knowledge) or (comment.style == "hint" and not self.config.hints):
                return
            if (not self._valid(generation, frame) or self.overlay_paused
                    or not self.config.enabled or not self.director.accept(comment, self.active_count)):
                self.dropped_results += 1
                return
            self.memory.record_comment(comment)
            self.recent_comments.append(comment.text)
            self.signals.comment.emit((generation, comment))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("本地推理失败: %s", exc)
            self.signals.status.emit({"model": f"本地推理失败，稍后重试：{str(exc)[:160]}"})
        finally:
            self.last_inference = time.monotonic() - started
            self.inference_phase = "idle"

    async def _main(self) -> None:
        self.memory = MemoryManager(self.data_dir / "memory.sqlite3")
        self.knowledge = GameKnowledgeBase(self.data_dir / "knowledge.json")
        self.vision = self._make_vision()
        self.director = CommentDirector(self.config)
        self.personality = PersonalityEngine(self.config)
        self.detector = GameEventDetector()
        self.governor = PerformanceGovernor(self.config)
        self.ledger = LatencyLedger(self.data_dir)
        telemetry_path = self.data_dir / "performance-v2.csv"
        new_telemetry = not telemetry_path.exists()
        telemetry = telemetry_path.open("a", encoding="utf-8", newline="")
        writer = csv.writer(telemetry)
        if new_telemetry:
            writer.writerow(["utc", "gpu_percent", "vram_gb", "inference_seconds", "capture_ms", "calls_per_minute", "dropped",
                             "mode", "backend", "target_hwnd", "inference_phase", "observe_seconds", "comment_seconds", "frame_age_seconds", "game_fps", "game_frame_time_ms", "measurement_id", "capture_running"])
        last_sample = -1e9
        try:
            await self._check_model()
            self.signals.windows.emit(enumerate_windows())
            while not self.closed.is_set():
                for _ in range(30):
                    try:
                        action, payload = self.commands.get_nowait()
                    except queue.Empty:
                        break
                    try:
                        await self._command(action, payload)
                    except Exception as exc:
                        log.exception("后台操作失败: %s", action)
                        self.signals.status.emit({"capture": f"操作失败：{str(exc)[:180]}"})
                now = time.monotonic()
                for trace_id, (comment, trace) in list(self.pending_comments.items()):
                    if comment.scene_revision is not None and comment.scene_revision!=self.scene_revision:
                        self.pending_comments.pop(trace_id,None)
                        self.ledger.finish(trace,'场景已失效（覆盖层回执等待中）')
                    elif trace['generation'] != self.generation:
                        self.pending_comments.pop(trace_id, None)
                        self.ledger.finish(trace, '输出过期（配置或观察状态变更）')
                    elif now >= comment.expires_at:
                        self.pending_comments.pop(trace_id, None)
                        self.why_silent = '输出过期（覆盖层未确认）'
                        if trace.get('cloud_frame_key') is not None:
                            self._count_cloud_expiry(trace['cloud_frame_key'], trace.get('cloud_expiry_session'))
                        self.ledger.finish(trace, self.why_silent)
                if now - last_sample >= 1:
                    last_sample = now
                    self.last_frame_age = max(0, now - self.analysis_frame_captured_at) if self.analysis_frame_captured_at and self.inference_phase != "idle" else 0
                    stats = self.governor.sample()
                    self.latest_gpu_stats=stats
                    while self.calls and now - self.calls[0] > 60:
                        self.calls.popleft()
                    dropped = (getattr(self.capture, "dropped", 0) if self.capture else 0) + self.dropped_results
                    gpu = stats.get("gpu_utilization")
                    used, total = stats.get("vram_used_gb"), stats.get("vram_total_gb")
                    self.signals.status.emit({"gpu": f"{gpu:.0f}%" if gpu is not None else "NVML 不可用",
                                              "memory": f"{used:.1f} / {total:.1f} GiB" if used is not None and total else "未知",
                                              "inference": f"{self.last_inference:.1f} 秒",
                                              "calls": f"{len(self.calls)} 次/分钟", "dropped": str(dropped),
                                              "governor": str(stats.get("reason") or f"{self.config.performance_mode} · 正常")})
                    if self.capture:
                        capture_message = self.capture.error or (getattr(self.capture, "status", "捕获中") if self.capture.running else "已停止采集")
                        warning = getattr(self.capture, "warning", "")
                        self.signals.status.emit({"capturing": self.capture.running, "capture": capture_message + (f" · {warning}" if warning else "")})
                    summary = self.ledger.summary()
                    if self.config.ai_mode == 'deepseek':
                        try:
                            usage = self.cloud_usage.summary()
                            estimate = usage['estimated_cny']
                            cost = f'{estimate:.6f} 元（高峰、输入未命中估算）' if estimate is not None else '未知'
                            self.signals.status.emit({'cloud_status':self.cloud_paused_reason or ('云端已授权' if self.cloud_authorized else '未授权'),
                                'cloud_usage':f"请求 {usage['requests']} 次，成功 {usage['success']} 次，失败 {usage['failed']} 次；输入 {usage['input_tokens'] if usage['input_tokens'] is not None else '未知'}，输出 {usage['output_tokens'] if usage['output_tokens'] is not None else '未知'} tokens；估算 {cost}；实际账单以平台为准"})
                        except CloudUsageError:
                            self.cloud_authorized = False
                            self.signals.status.emit({'cloud_status':'用量记录不可读取，已暂停'})
                    lat, model = summary['latency'], summary['model_latency']
                    timeout_count = summary['counts'].get('timeouts', 0)
                    expired_count = summary['counts'].get('expired', 0)
                    latest_displayed = next((r.get('end_to_end_seconds') for r in reversed(self.ledger.records) if r.get('displayed')),None)
                    if self.config.ai_mode == 'deepseek':
                        lat, model, latest_displayed = self._cloud_metrics()
                        timeout_count, expired_count = self._cloud_diagnostic_counts()
                    fmt = lambda value: f'{value:.3f} 秒' if value is not None else '暂无实际显示样本'
                    self.signals.status.emit({'backend':getattr(self.capture,'backend','stopped'),
                        'last_inference':fmt(self.last_inference), 'average_inference':fmt(model['average']),
                        'end_to_end':fmt(latest_displayed),
                        'p50':fmt(lat['p50']), 'p95':fmt(lat['p95']),
                        'max_latency':fmt(lat['maximum']), 'timeout_count':timeout_count, 'expired_count':expired_count,
                        'calls_per_minute':len(self.calls),'comments_per_minute':summary['comments_per_minute'],
                        'generated':summary['counts'].get('generated',0),'shown':summary['counts'].get('shown',0),
                        'filtered':summary['counts'].get('filtered',0),'cooldown':f'{self.cooldown_remaining:.1f} 秒',
                        **self.automatic_status(stats),**self._batch_status(stats,now)})
                    from datetime import datetime, timezone
                    # Rotating by bounded file size keeps telemetry from growing forever.
                    if telemetry.tell() < 10_000_000:
                        writer.writerow([datetime.now(timezone.utc).isoformat(), stats.get("gpu_utilization", ""),
                                         stats.get("vram_used_gb", ""), round(self.last_inference, 3),
                                         getattr(self.capture, "capture_ms", "") if self.capture and self.capture.running else "", len(self.calls), dropped,
                                         self.config.benchmark_mode, getattr(self.capture, "backend", "") if self.capture and self.capture.running else "stopped",
                                         self.config.target_hwnd, self.inference_phase, round(self.last_observation, 3),
                                         round(self.last_generation, 3), round(self.last_frame_age, 3), "", "", self.measurement_id, bool(self.capture and self.capture.running)])
                        telemetry.flush()
                if self.analysis_task is not None and self.analysis_task.done():
                    await asyncio.gather(self.analysis_task, return_exceptions=True)
                    self.analysis_task = None
                if self.config.target_visible>0:
                    self._drain_batch(now)
                if self.capture is not None and self.capture.running:
                    with self.lifecycle_lock:
                        source_capture = self.capture
                        source_session = self._cloud_expiry_session
                        source_epoch = self.capture_epoch
                        source_generation = self.generation
                        source_cloud = self.config.ai_mode == 'deepseek'
                        source_capture.set_fps(self.config.capture_fps)
                        frame = source_capture.latest()
                    if frame is not None:
                        if now-frame.captured_at >= self.config.frame_max_age:
                            if source_cloud:
                                self._count_cloud_frame_expiry(frame, source_session, source_epoch, source_generation, source_capture)
                            self.dropped_results += 1
                            self.why_silent = '输出过期（旧截图）'
                        else:
                            with self.lifecycle_lock:
                                if (source_session == self._cloud_expiry_session and source_epoch == self.capture_epoch
                                        and source_generation == self.generation and self.capture is source_capture
                                        and source_capture.running):
                                    self._offer_frame(frame)
                    if not self.governor.allow_inference:
                        self.why_silent = '性能保护'
                    cloud_allowed = (self.config.ai_mode != 'deepseek' or
                        (self.cloud_authorized and self.config.enabled and self.config.density > 0 and not self.overlay_paused
                         and self.config.target_hwnd and self.capture.backend == 'wgc-window'
                         and self.capture.config.target_hwnd == self.config.target_hwnd
                         and self.capture.config.capture_backend == 'wgc'))
                    candidate = self.scheduler.take(busy=self.analysis_task is not None,
                        allowed=self.model_ready and self.governor.allow_inference and self.inference_ready(now) and self.config.benchmark_mode!='overlay'
                            and cloud_allowed
                            and (self.config.target_visible<=0 or self._batch_demand(now)>0),
                        periodic_interval=(self.config.cloud_interval_seconds if self.config.ai_mode=='deepseek' else
                            (min(self.config.analysis_interval,self.config.realtime_min_interval) if self.config.target_visible>0 else self.config.analysis_interval))*self.governor.interval_multiplier,
                        minimum_interval=(self.config.cloud_interval_seconds if self.config.ai_mode=='deepseek' else self.config.realtime_min_interval)*self.governor.interval_multiplier, now=now)
                    if candidate:
                        frame, self._trigger_evidence_at = candidate
                        if now-frame.captured_at < self.config.frame_max_age:
                            self.analysis_frame_captured_at = frame.captured_at
                            if source_cloud:
                                task = self._analyze(frame,source_generation,scene_revision=self.scene_revision, cloud_session=source_session, capture_epoch=source_epoch)
                            else:
                                task = self._analyze(frame,source_generation,scene_revision=self.scene_revision)
                            self.analysis_task = asyncio.create_task(task)
                        else:
                            if source_cloud:
                                self._count_cloud_frame_expiry(frame, source_session, source_epoch, source_generation, source_capture)
                            self.dropped_results += 1
                            self.why_silent = '输出过期（等待期间截图过时）'
                await asyncio.sleep(.05)
        finally:
            await self._cancel_analysis()
            if hasattr(self.vision, 'aclose'):
                await self.vision.aclose()
            self._discard_batch('输出过期（程序退出前候选未入场）')
            for comment, trace in list(self.pending_comments.values()):
                self.ledger.finish(trace,'输出过期（程序退出前未实际显示）')
            self.pending_comments.clear()
            (self.data_dir/'latency-summary-v4.json').write_text(__import__('json').dumps(self.ledger.summary(),ensure_ascii=False,indent=2),encoding='utf-8')
            if self.capture:
                self.capture.stop()
            self.memory.close()
            self.governor.close()
            if hasattr(self.knowledge, "close"):
                self.knowledge.close()
            telemetry.close()
