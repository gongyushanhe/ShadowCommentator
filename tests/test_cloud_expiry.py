"""Expiry counts frames once; cancellation, overwrite and scene change are separate."""
import asyncio
import threading
import time
from types import SimpleNamespace

import numpy as np
from shadowcommentator.app.diagnostics import LatencyLedger
from shadowcommentator.app.runtime import Runtime
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import AnalysisResult, CommentResponse, EventType, Frame, GameEvent, VisionObservation


def setup(tmp_path):
    config = AppConfig(ai_mode='deepseek', frame_max_age=12, comment_ttl=2, density=100)
    signal = SimpleNamespace(emit=lambda value: None)
    runtime = Runtime(config, tmp_path, SimpleNamespace(status=signal, comment=signal))
    runtime.capture = SimpleNamespace(running=True, stop=lambda: None)
    runtime.ledger = LatencyLedger(tmp_path)
    runtime.cloud_authorized = True
    runtime.governor = SimpleNamespace(vision_edge_limit=None, record_inference=lambda _: None)
    runtime.memory = SimpleNamespace(context=lambda: '{}', record_event=lambda _: None)
    runtime.detector = SimpleNamespace(update=lambda observation, frame: GameEvent(EventType.UNKNOWN, .8, False, ['可见敌人']))
    runtime.director = SimpleNamespace(decide=lambda *a, **k: {'accepted': False, 'reason': '输出过期', 'cooldown_remaining': 0})
    return runtime


def frame(seconds=0, sequence=1):
    return Frame(np.zeros((16, 16, 3), dtype=np.uint8), time.monotonic()-seconds, sequence, 'wgc-window')


def test_preanalysis_expiry_deduplicates_and_ignores_queue_replacement(tmp_path):
    runtime = setup(tmp_path)
    old = frame(15)
    session, epoch, generation, capture = runtime._cloud_expiry_session, runtime.capture_epoch, runtime.generation, runtime.capture
    runtime._count_cloud_frame_expiry(old, session, epoch, generation, capture)
    runtime._count_cloud_frame_expiry(old, session, epoch, generation, capture)
    assert runtime._cloud_diagnostic_counts()[1] == 1
    # Replaced frames and cancellation do not invoke the time-expiry counter.
    runtime.scheduler.offer(frame(), {})
    runtime.scheduler.offer(frame(sequence=2), {})
    assert runtime._cloud_diagnostic_counts()[1] == 1


def test_return_after_frame_deadline_and_comment_ttl_count_once(tmp_path):
    async def run():
        runtime = setup(tmp_path)
        async def analyze(frame, context=''):
            now = time.monotonic()
            return AnalysisResult(VisionObservation(event_type=EventType.UNKNOWN, confidence=.8, evidence=['可见敌人']), CommentResponse(text='这阵仗有点大'), now, now, now)
        runtime.vision = SimpleNamespace(analyze=analyze, last_ollama_metrics={})
        await runtime._analyze(frame(15), runtime.generation)
        assert runtime._cloud_diagnostic_counts()[1] == 1
        # Still within frame_max_age, but outside the shorter comment TTL.
        await runtime._analyze(frame(3, 2), runtime.generation)
        assert runtime._cloud_diagnostic_counts()[1] == 2
    asyncio.run(run())


def test_inflight_return_after_expiry_and_cancel_are_distinct(tmp_path):
    async def run():
        runtime = setup(tmp_path)
        entered, release = asyncio.Event(), asyncio.Event()
        async def analyze(frame, context=''):
            entered.set()
            await release.wait()
            now = time.monotonic()
            return AnalysisResult(VisionObservation(), CommentResponse(), now, now, now)
        runtime.vision = SimpleNamespace(analyze=analyze, last_ollama_metrics={})
        original = frame(11.99)
        task = asyncio.create_task(runtime._analyze(original, runtime.generation))
        await entered.wait()
        await asyncio.sleep(.03)
        release.set()
        await task
        assert runtime._cloud_diagnostic_counts()[1] == 1
        entered.clear(); release.clear()
        task = asyncio.create_task(runtime._analyze(frame(), runtime.generation))
        await entered.wait()
        runtime.send('cloud_disable')
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert runtime._cloud_diagnostic_counts()[1] == 0
    asyncio.run(run())


def test_old_session_late_drop_and_restart_do_not_pollute_new_session(tmp_path):
    runtime = setup(tmp_path)
    old, session, epoch, generation, capture = frame(20), runtime._cloud_expiry_session, runtime.capture_epoch, runtime.generation, runtime.capture
    runtime.send('stop_capture')
    runtime.send('start_capture')
    runtime._count_cloud_frame_expiry(old, session, epoch, generation, capture)
    assert runtime._cloud_diagnostic_counts()[1] == 0
    runtime.send('cloud_enable', {'api_key': 'test-only'})
    runtime._count_cloud_expiry((epoch, old.sequence, old.captured_at), session)
    assert runtime._cloud_diagnostic_counts()[1] == 0


def test_threaded_late_expiry_after_revocation_is_not_new_session(tmp_path):
    runtime = setup(tmp_path)
    old = frame(20)
    session, epoch, generation, capture = runtime._cloud_expiry_session, runtime.capture_epoch, runtime.generation, runtime.capture
    entered, resume = threading.Event(), threading.Event()
    def worker():
        entered.set(); resume.wait(2)
        runtime._count_cloud_frame_expiry(old, session, epoch, generation, capture)
    thread = threading.Thread(target=worker)
    thread.start(); assert entered.wait(2)
    runtime.send('cloud_disable')
    resume.set(); thread.join(2)
    assert not thread.is_alive()
    assert runtime._cloud_diagnostic_counts()[1] == 0
