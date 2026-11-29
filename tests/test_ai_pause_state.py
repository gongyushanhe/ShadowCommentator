"""Automatic readiness is separate from Ollama connectivity and completed work."""
import asyncio
import time
from types import SimpleNamespace

from shadowcommentator.app.diagnostics import LatencyLedger
from shadowcommentator.app.runtime import Runtime
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType, Frame, VisionObservation


def status_runtime():
    runtime = Runtime.__new__(Runtime)
    runtime.config = AppConfig()
    runtime.capture = SimpleNamespace(running=True)
    runtime.overlay_paused = False
    runtime.model_ready = True
    runtime.governor = SimpleNamespace(allow_inference=False)
    runtime.inference_phase = 'idle'
    runtime.why_silent = '等待有效画面'
    return runtime


def test_connected_model_does_not_imply_automatic_ai_can_run():
    runtime = status_runtime()
    state = runtime.automatic_status({'reason': '显存达到14GiB，降至13GiB后恢复',
                                      'vram_used_gb': 14.9})
    assert '暂停' in state['ai_state']
    assert '13GiB' in state['why_silent'] and '14.9' in state['why_silent']
    assert runtime.model_ready  # Connectivity remains a separate, true fact.


def test_no_capture_is_not_reported_as_active_automatic_observation():
    runtime = status_runtime()
    runtime.capture.running = False
    assert runtime.automatic_status({})['ai_state'] == '未开始观察'


def test_running_inference_is_reported_even_if_new_work_is_blocked():
    runtime = status_runtime()
    runtime.inference_phase = 'analyze'
    assert runtime.automatic_status({})['ai_state'] == '正在推理'


def test_recovery_reports_observation_without_resetting_the_gate():
    runtime = status_runtime()
    runtime.governor.allow_inference = True
    assert runtime.automatic_status({})['ai_state'] == '自动观察中'


def test_recovery_does_not_display_stale_protection_reason():
    runtime = status_runtime()
    runtime.why_silent = '性能保护'
    runtime.governor.allow_inference = True
    state = runtime.automatic_status({'vram_used_gb': 12.8})
    assert state['ai_state'] == '自动观察中'
    assert '保护已解除' in state['why_silent']


def test_overlay_benchmark_mode_explains_why_capture_is_not_running():
    runtime = status_runtime()
    runtime.capture = None
    runtime.config.benchmark_mode = 'overlay'
    state = runtime.automatic_status({})
    assert state['ai_state'] == '仅弹幕模式' and 'B模式' in state['why_silent']


def test_zero_density_is_explicitly_disabled_even_with_connected_model():
    runtime = status_runtime()
    runtime.config.density = 0
    state = runtime.automatic_status({})
    assert state['ai_state'] == '自动评论已关闭' and '密度为0' in state['why_silent']


def test_completed_inference_is_not_discarded_only_because_vram_is_now_high(tmp_path):
    import numpy as np
    emitted, decisions = [], []
    signals = SimpleNamespace(status=SimpleNamespace(emit=lambda patch: None),
                              comment=SimpleNamespace(emit=emitted.append))
    runtime = Runtime(AppConfig(), tmp_path, signals)
    runtime._valid = lambda *args: True
    runtime.ledger = LatencyLedger(tmp_path)
    runtime._trigger_evidence_at = time.monotonic()
    runtime.governor = SimpleNamespace(allow_inference=False, record_inference=lambda seconds: None)
    runtime.memory = SimpleNamespace(context=lambda *args: '', record_event=lambda event: None)
    runtime.knowledge = SimpleNamespace(format_context=lambda *args, **kwargs: '')
    runtime.personality = SimpleNamespace(prompt=lambda event: '')
    event = SimpleNamespace(type=EventType.COMBAT, confidence=.8, confirmed=True,
                            evidence=['画面中人物移动'], scene='', boss_id=None,
                            first_evidence_at=time.monotonic())
    runtime.detector = SimpleNamespace(update=lambda *args: event)
    def decide(*args, **kwargs):
        decisions.append(True)
        return {'accepted': True, 'reason': '允许显示', 'cooldown_remaining': 0}
    runtime.director = SimpleNamespace(decide=decide)
    async def analyze(frame, **kwargs):
        now = time.monotonic()
        return SimpleNamespace(t1=now, t2=now, t3=now, preprocess_seconds=0,
             parse_error='', observation=VisionObservation(event_type=EventType.COMBAT,
                 confidence=.8, evidence=['画面中人物移动'], summary='人物移动'),
             comment=SimpleNamespace(text='动作挺快', style='normal'))
    runtime.vision = SimpleNamespace(analyze=analyze)
    frame = Frame(np.zeros((90, 160, 3), dtype=np.uint8), time.monotonic(), 1, 'synthetic-test')
    asyncio.run(runtime._analyze(frame, runtime.generation))
    assert decisions == [True]
    assert len(emitted) == 1 and runtime.pending_comments
    assert not runtime.governor.allow_inference  # New GPU work remains blocked.
