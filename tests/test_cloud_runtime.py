from datetime import datetime, timezone
import asyncio
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import pytest
import numpy as np

from shadowcommentator.app.cloud_usage import CloudUsage, CloudUsageError
from shadowcommentator.config import AppConfig


def test_cloud_config_never_serializes_key():
    config = AppConfig.model_validate({'api_key':'test-secret', 'ai_mode':'deepseek'})
    assert 'test-secret' not in config.model_dump_json()
    assert config.cloud_image_long_edge == 960


def test_cloud_limit_persists_across_instances(tmp_path):
    config = AppConfig(cloud_limit_per_minute=1)
    now = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
    usage = CloudUsage(tmp_path)
    request_id = usage.reserve(config, now)
    usage.finish(request_id, True, {'prompt_tokens':100, 'completion_tokens':10})
    with pytest.raises(CloudUsageError, match='每分钟'):
        CloudUsage(tmp_path).reserve(config, now)
    assert 'test-secret' not in usage.path.read_text(encoding='utf-8')


def test_unknown_usage_fails_closed_with_budget_guard(tmp_path):
    config = AppConfig(cloud_stop_on_budget=True)
    usage = CloudUsage(tmp_path)
    now = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)
    usage.reserve(config, now)
    with pytest.raises(CloudUsageError, match='用量不完整'):
        usage.reserve(config, now)


def test_corrupt_usage_fails_closed(tmp_path):
    usage = CloudUsage(tmp_path)
    usage.path.write_text('{oops', encoding='utf-8')
    with pytest.raises(CloudUsageError, match='损坏'):
        usage.reserve(AppConfig())


def test_two_processes_cannot_both_reserve_last_slot(tmp_path):
    script = '''
import sys
from shadowcommentator.config import AppConfig
from shadowcommentator.app.cloud_usage import CloudUsage, CloudUsageError
try:
    CloudUsage(sys.argv[1]).reserve(AppConfig(cloud_limit_per_minute=1))
    print('reserved')
except CloudUsageError:
    print('denied')
'''
    processes = [subprocess.Popen([sys.executable, '-c', script, str(tmp_path)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(2)]
    responses = [p.communicate(timeout=20) for p in processes]
    assert [p.returncode for p in processes] == [0, 0], responses
    assert sorted(out.strip() for out, _ in responses) == ['denied', 'reserved']


def test_cloud_resolution_restarts_capture_with_new_limit(tmp_path, monkeypatch):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    configs = []
    class FakeCapture:
        def __init__(self, config):
            self.config = config
            self.running = False
            configs.append(config)
        def start(self): self.running = True
        def stop(self): self.running = False
    monkeypatch.setattr('shadowcommentator.app.runtime.CaptureManager', FakeCapture)
    async def scenario():
        config = AppConfig(ai_mode='deepseek', target_hwnd=123, cloud_image_long_edge=960)
        runtime = Runtime(config, tmp_path, RuntimeSignals())
        runtime.director = SimpleNamespace(config=config)
        runtime.governor = SimpleNamespace(config=config)
        runtime.vision = SimpleNamespace(config=config.model_copy(deep=True))
        async def check(): pass
        runtime._check_model = check
        runtime.send('start_capture')
        await runtime._command(*runtime.commands.get_nowait())
        assert configs[-1].input_width == 960 and configs[-1].input_height == 960
        previous_generation = runtime.generation
        runtime.send('settings_changed', config.model_copy(update={'cloud_image_long_edge':1280}).model_dump())
        assert runtime.generation > previous_generation and not runtime.capture.running
        await runtime._command(*runtime.commands.get_nowait())
        assert runtime.capture.running
        assert configs[-1].input_width == 1280 and configs[-1].input_height == 1280
        assert configs[-1].capture_backend == 'wgc'
    asyncio.run(scenario())


def test_cloud_not_ready_does_not_report_ollama(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    runtime = Runtime(AppConfig(ai_mode='deepseek'), tmp_path, RuntimeSignals())
    runtime.capture = SimpleNamespace(running=True)
    status = runtime.automatic_status({})
    assert status['ai_state'] == '云端未就绪'
    assert '尚未授权' in status['why_silent']
    assert 'Ollama' not in status['why_silent']


def test_incomplete_attempt_makes_token_totals_unknown(tmp_path):
    usage = CloudUsage(tmp_path)
    config = AppConfig()
    first = usage.reserve(config)
    usage.finish(first, True, {'prompt_tokens':100, 'completion_tokens':10})
    usage.reserve(config)
    assert usage.summary()['input_tokens'] is None
    assert usage.summary()['output_tokens'] is None


def test_cloud_metrics_never_mix_modes_or_sessions(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    runtime = Runtime(AppConfig(ai_mode='deepseek'), tmp_path, RuntimeSignals())
    runtime.ledger = SimpleNamespace(records=[
        {'model':'local', 'measurement_id':runtime.measurement_id, 'displayed':True, 'end_to_end_seconds':99, 'model_seconds':88},
        {'model':'deepseek-flash', 'measurement_id':'old', 'displayed':True, 'end_to_end_seconds':77, 'model_seconds':66},
        {'model':'deepseek-flash', 'measurement_id':runtime.measurement_id, 'displayed':True, 'sample_kind':'real_game', 'end_to_end_seconds':2, 'model_seconds':1},
    ])
    lat, model, latest = runtime._cloud_metrics()
    assert lat['p50'] == 2 and lat['p95'] is None
    assert model['average'] == 1 and latest == 2


def test_cloud_diagnostics_ignore_old_sessions_and_local_mode(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    runtime = Runtime(AppConfig(ai_mode='deepseek'), tmp_path, RuntimeSignals())
    runtime.ledger = SimpleNamespace(records=[
        {'model':'local', 'measurement_id':runtime.measurement_id, 'reason':'模型请求超时'},
        {'model':'deepseek-flash', 'measurement_id':'old', 'reason':'输出过期'},
        {'model':'deepseek-flash', 'measurement_id':runtime.measurement_id, 'reason':'模型请求超时'},
        {'model':'deepseek-flash', 'measurement_id':runtime.measurement_id, 'reason':'输出过期'},
        {'model':'deepseek-flash', 'measurement_id':runtime.measurement_id, 'reason':'实际显示',
         'displayed':True, 'sample_kind':'real_game', 'end_to_end_seconds':3.5},
        {'model':'deepseek-flash', 'measurement_id':runtime.measurement_id, 'reason':'输出过期',
         'displayed':False, 'sample_kind':'real_game', 'end_to_end_seconds':100},
    ])
    # Expiry is counted from actual deadline drops, not reason text in the ledger.
    runtime._count_cloud_expiry((1, 1, 1.0), runtime._cloud_expiry_session)
    runtime._count_cloud_expiry((1, 2, 2.0), runtime._cloud_expiry_session)
    assert runtime._cloud_diagnostic_counts() == (1, 2)
    lat, _, _ = runtime._cloud_metrics()
    assert lat['maximum'] == 3.5


def test_cloud_disable_while_reserve_waits_prevents_post(tmp_path, monkeypatch):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    from shadowcommentator.app.diagnostics import LatencyLedger
    from shadowcommentator.contracts import Frame
    runtime = Runtime(AppConfig(ai_mode='deepseek', target_hwnd=123), tmp_path, RuntimeSignals())
    runtime.ledger = LatencyLedger(tmp_path)
    runtime.cloud_authorized = True
    runtime.capture = SimpleNamespace(running=True, backend='wgc-window',
        config=SimpleNamespace(target_hwnd=123, capture_backend='wgc'))
    runtime.governor = SimpleNamespace(vision_edge_limit=None)
    runtime.memory = SimpleNamespace(context=lambda: '{}')
    entered, release = threading.Event(), threading.Event()
    finished, posts = [], []
    def reserve(config):
        entered.set()
        assert release.wait(5)
        return 'reserved'
    runtime.cloud_usage = SimpleNamespace(reserve=reserve, finish=lambda *args: finished.append(args))
    async def analyze(frame, context):
        runtime.vision.on_request(time.monotonic())
        posts.append(True)
    runtime.vision = SimpleNamespace(analyze=analyze, config=runtime.config.model_copy(deep=True),
                                     last_timings={}, last_usage=None)
    monkeypatch.setattr('shadowcommentator.capture.manager.window_rect', lambda hwnd: (0, 0, 100, 100))
    frame = Frame(np.zeros((2, 2, 3), dtype=np.uint8), time.monotonic(), 1, 'wgc-window')
    thread = threading.Thread(target=lambda: asyncio.run(runtime._analyze(frame, runtime.generation)))
    thread.start()
    try:
        assert entered.wait(5)
        runtime.send('cloud_disable')
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert posts == []
    assert finished and finished[0][0] == 'reserved' and finished[0][1] is False


def test_cloud_result_from_old_scene_is_discarded(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    from shadowcommentator.app.diagnostics import LatencyLedger
    from shadowcommentator.contracts import AnalysisResult, CommentResponse, Frame, VisionObservation
    async def scenario():
        runtime = Runtime(AppConfig(ai_mode='deepseek', target_hwnd=123), tmp_path, RuntimeSignals())
        runtime.ledger = LatencyLedger(tmp_path)
        runtime.capture = SimpleNamespace(running=True)
        runtime.governor = SimpleNamespace(vision_edge_limit=None, record_inference=lambda _: None)
        runtime.memory = SimpleNamespace(context=lambda: '{}')
        runtime.detector = SimpleNamespace(update=lambda *_: pytest.fail('旧场景不得进入事件识别'))
        started, release = asyncio.Event(), asyncio.Event()
        async def analyze(frame, context):
            started.set()
            await release.wait()
            now = time.monotonic()
            return AnalysisResult(VisionObservation(), CommentResponse(text='旧弹幕'), now, now, now)
        runtime.vision = SimpleNamespace(analyze=analyze, config=runtime.config.model_copy(deep=True), last_stream_timings={})
        frame = Frame(np.zeros((2, 2, 3), dtype=np.uint8), time.monotonic(), 1, 'wgc-window')
        task = asyncio.create_task(runtime._analyze(frame, runtime.generation, scene_revision=runtime.scene_revision))
        await started.wait()
        runtime.scene_revision += 1
        release.set()
        await task
        assert runtime.dropped_results == 1
    asyncio.run(scenario())


def test_cloud_default_density_detects_scene_changes(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    runtime = Runtime(AppConfig(ai_mode='deepseek', target_visible=0), tmp_path, RuntimeSignals())
    seen = []
    runtime.visual_revision_detector = SimpleNamespace(update=lambda frame: {'changed':True, 'reason':'场景变化'})
    runtime._advance_scene = seen.append
    runtime.detector = SimpleNamespace(inspect_frame=lambda frame: {})
    runtime.scheduler = SimpleNamespace(offer=lambda frame, signal: None)
    runtime._offer_frame(object())
    assert seen == ['场景变化']


def test_switching_to_cloud_clears_local_latency(tmp_path):
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    async def scenario():
        config = AppConfig()
        runtime = Runtime(config, tmp_path, RuntimeSignals())
        runtime.director = SimpleNamespace(config=config)
        runtime.governor = SimpleNamespace(config=config)
        runtime.vision = SimpleNamespace()
        runtime.last_inference = runtime.last_observation = runtime.last_generation = 9
        old_id = runtime.measurement_id
        async def check(): pass
        runtime._check_model = check
        await runtime._command('settings_changed', config.model_copy(update={'ai_mode':'deepseek'}).model_dump())
        assert runtime.last_inference == runtime.last_observation == runtime.last_generation == 0
        assert runtime.measurement_id != old_id
    asyncio.run(scenario())


def test_cloud_slow_stream_increments_runtime_timeout_ledger(tmp_path, monkeypatch):
    import httpx
    from shadowcommentator.app.runtime import Runtime, RuntimeSignals
    from shadowcommentator.app.diagnostics import LatencyLedger
    from shadowcommentator.contracts import Frame
    from shadowcommentator.vision.deepseek import DeepSeekVisionProvider
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(.01)
                yield b': keep-alive\n\n'
        async def aclose(self):
            pass
    async def scenario():
        config = AppConfig(ai_mode='deepseek', target_hwnd=123)
        runtime = Runtime(config, tmp_path, RuntimeSignals())
        runtime.ledger = LatencyLedger(tmp_path)
        runtime.cloud_authorized = True
        runtime.capture = SimpleNamespace(running=True, backend='wgc-window',
            config=SimpleNamespace(target_hwnd=123, capture_backend='wgc'))
        runtime.governor = SimpleNamespace(vision_edge_limit=None)
        runtime.memory = SimpleNamespace(context=lambda: '{}')
        runtime.vision = DeepSeekVisionProvider(config, api_key='test-key',
            client_factory=lambda: httpx.AsyncClient(base_url='https://api.deepseek.com',
                transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream()))))
        object.__setattr__(runtime.vision.config, 'request_timeout', .06)
        monkeypatch.setattr('shadowcommentator.capture.manager.window_rect', lambda hwnd: (0, 0, 100, 100))
        frame = Frame(np.zeros((2, 2, 3), dtype=np.uint8), time.monotonic(), 1, 'wgc-window')
        try:
            await runtime._analyze(frame, runtime.generation)
            assert runtime.ledger.counts['timeouts'] == 1
            assert runtime.ledger.records[-1]['reason'] == '模型请求超时'
            assert runtime.ledger.records[-1]['model'] == 'deepseek-flash'
            assert runtime._cloud_diagnostic_counts() == (1, 0)
            assert not runtime.cloud_authorized
        finally:
            await runtime.vision.aclose()
    asyncio.run(scenario())
