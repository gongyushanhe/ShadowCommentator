"""Offline integration: one authorized window frame through to paint ACK."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import numpy as np

from shadowcommentator.app.diagnostics import LatencyLedger
from shadowcommentator.app.runtime import Runtime
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType, Frame, GameEvent
from shadowcommentator.vision.deepseek import DeepSeekVisionProvider


def test_cloud_frame_to_paint_ack_and_reject_desktop(tmp_path, monkeypatch):
    async def case():
        requests, comments = [], []
        config = AppConfig(ai_mode='deepseek', target_hwnd=123, density=100,
                           cloud_streaming=False, latency_sample_kind='real_game')
        signals = SimpleNamespace(status=SimpleNamespace(emit=lambda value: None),
                                  comment=SimpleNamespace(emit=comments.append))
        runtime = Runtime(config, tmp_path, signals)
        runtime.cloud_authorized = True
        runtime.capture = SimpleNamespace(running=True, backend='wgc-window',
                                          config=config.model_copy(update={'capture_backend': 'wgc'}))
        runtime.ledger = LatencyLedger(tmp_path)
        runtime.governor = SimpleNamespace(vision_edge_limit=None, record_inference=lambda seconds: None)
        runtime.memory = SimpleNamespace(context=lambda: '{}', record_event=lambda event: None,
                                         record_comment=lambda comment: None)
        runtime.detector = SimpleNamespace(update=lambda observation, frame: GameEvent(
            EventType.UNKNOWN, .8, False, ['画面有敌人'], occurred_at=frame.captured_at))
        runtime.director = SimpleNamespace(
            decide=lambda *args, **kwargs: {'accepted': True, 'reason': '通过', 'cooldown_remaining': 0},
            commit=lambda *args: None)
        monkeypatch.setattr('shadowcommentator.capture.manager.window_rect', lambda hwnd: (0, 0, 800, 600))
        def handler(request):
            requests.append(request)
            payload = {'e':'unknown','c':.8,'f':'画面有敌人','t':'这架势有点隆重','s':'humor','b':''}
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop', 'message':{
                'content': json.dumps(payload, ensure_ascii=False)}}],
                'usage':{'prompt_tokens':100, 'completion_tokens':20}})
        provider = DeepSeekVisionProvider(config, api_key='test-secret', streaming=False,
            client_factory=lambda: httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(handler)))
        runtime.vision = provider
        frame = Frame(np.zeros((100, 160, 3), dtype=np.uint8), time.monotonic(), 1, 'wgc-window')
        await runtime._analyze(frame, runtime.generation)
        assert len(requests) == 1
        assert len(comments) == 1
        comment = comments[0][1]
        assert comment.text
        assert runtime.ledger.summary()['counts'].get('shown', 0) == 0
        await runtime._command('comment_submitted', {'trace_id':comment.trace_id, 'at':time.monotonic()})
        await runtime._command('comment_visible', {'trace_id':comment.trace_id, 'at':time.monotonic(),
                                                   'location':{'device':'DISPLAY2'}})
        record = runtime.ledger.records[-1]
        assert record['displayed'] and record['location']['device'] == 'DISPLAY2'
        assert record['cloud_t0'] <= record['cloud_t1'] <= record['cloud_t2'] <= record['cloud_t4'] <= record['cloud_t5'] <= record['cloud_t6'] <= record['cloud_t7']
        assert runtime.cloud_usage.summary()['requests'] == 1
        assert 'test-secret' not in runtime.cloud_usage.path.read_text(encoding='utf-8')
        desktop = Frame(frame.image, time.monotonic(), 2, 'mss-visible-region')
        await runtime._analyze(desktop, runtime.generation)
        assert len(requests) == 1
        await provider.aclose()
    asyncio.run(case())
