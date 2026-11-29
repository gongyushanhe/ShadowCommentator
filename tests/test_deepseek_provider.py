import asyncio
import base64
import json
import time

import httpx
import numpy as np
import pytest

from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Frame
from shadowcommentator.vision.deepseek import DeepSeekVisionProvider, _first_comment_text
from shadowcommentator.vision.engine import VisionError


def test_first_comment_text_handles_escaped_quotes_and_partial_unicode():
    assert not _first_comment_text('{"f":"含有 \\"t\\":\\"误导", "t":"')
    assert not _first_comment_text('{"t":"\\u4')
    assert _first_comment_text('{"t":"\\u4f60')
    assert _first_comment_text('{"f":"hello", "t":"你')


def test_nonstream_real_image_payload_and_reused_client():
    requests = []
    payload = {'e':'unknown','c':0.7,'f':'人物站在山路','t':'走这路可够绕的','s':'humor','b':''}
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(payload, ensure_ascii=False)}}], 'usage':{'prompt_tokens':100,'completion_tokens':20}})
    def factory():
        return httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(handler))
    async def run():
        provider = DeepSeekVisionProvider(AppConfig(), api_key='test-key', streaming=False, image_long_edge=800, client_factory=factory)
        await provider.warmup()
        client = provider._http
        image = np.zeros((900, 1600, 3), dtype=np.uint8)
        for i in range(2):
            result = await provider.analyze(Frame(image, time.monotonic(), i, 'wgc-window'))
            assert result.comment.text
            assert provider._http is client
        body = json.loads(requests[0].content)
        assert body['model'] == 'deepseek-flash'
        assert body['thinking'] == {'type':'disabled'}
        url = body['messages'][1]['content'][1]['image_url']['url']
        assert base64.b64decode(url.split(',',1)[1]).startswith(b'\xff\xd8')
        assert provider.last_preprocess['output_shape'][:2] == [450, 800]
        assert provider.last_usage['prompt_tokens'] == 100
        await provider.aclose()
    asyncio.run(run())


def test_stream_valid_and_truncated():
    result = '{"e":"unknown","c":0.7,"f":"画面","t":"很有气势","s":"humor","b":""}'
    chunks = [result[:15], result[15:40], result[40:]]
    events = ''.join('data: '+json.dumps({'choices':[{'delta':{'content':part},'finish_reason':None}]}, ensure_ascii=False)+'\n\n' for part in chunks)
    events += 'data: '+json.dumps({'choices':[{'delta':{},'finish_reason':'stop'}], 'usage':{'prompt_tokens':5,'completion_tokens':9}})+'\n\n'
    def factory():
        return httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(lambda request: httpx.Response(200, text=events+'data: [DONE]\n\n')))
    async def run():
        p = DeepSeekVisionProvider(AppConfig(), api_key='test-key', client_factory=factory)
        text = await p._chat([{'role':'user','content':'JSON','images':['a']}], {})
        assert json.loads(text)['t'] == '很有气势'
        assert p.last_stream_timings['first_json'] <= p.last_stream_timings['first_comment'] <= p.last_stream_timings['complete']
        assert p.last_usage['completion_tokens'] == 9
        await p.aclose()
        async def broken():
            q = DeepSeekVisionProvider(AppConfig(), api_key='test-key', client_factory=lambda: httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(lambda request: httpx.Response(200, text=events))))
            try:
                try: await q._chat([{'role':'user','content':'JSON'}], {})
                except VisionError as exc: assert '中断' in str(exc)
                else: raise AssertionError('incomplete stream accepted')
            finally: await q.aclose()
        await broken()
    asyncio.run(run())


def test_before_request_rejects_without_network():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(500)
    def reject():
        raise VisionError('授权已撤销')
    async def run():
        p = DeepSeekVisionProvider(AppConfig(), api_key='test-key', before_request=reject,
            client_factory=lambda: httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(handler)))
        try:
            with pytest.raises(VisionError, match='授权已撤销'):
                await p._chat([{'role':'user','content':'JSON'}], {})
            assert not calls
            assert p.last_timings['t1'] is None
        finally:
            await p.aclose()
    asyncio.run(run())


def test_overall_timeout_cancels_keepalive_stream_and_closes_response():
    calls = []
    class SlowStream(httpx.AsyncByteStream):
        closed = False
        async def __aiter__(self):
            while True:
                await asyncio.sleep(.01)
                yield b': keep-alive\n\n'
        async def aclose(self):
            self.closed = True
    stream = SlowStream()
    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=stream)
    async def run():
        p = DeepSeekVisionProvider(AppConfig(), api_key='test-key',
            client_factory=lambda: httpx.AsyncClient(base_url='https://api.deepseek.com', transport=httpx.MockTransport(handler)))
        # Keep the public config's normal lower bound; shorten only this simulated test.
        object.__setattr__(p.config, 'request_timeout', .06)
        try:
            with pytest.raises(VisionError, match='总时限'):
                await p._chat([{'role':'user','content':'JSON'}], {})
            assert len(calls) == 1
            assert stream.closed
            assert p._busy.acquire(blocking=False)
            p._busy.release()
        finally:
            await p.aclose()
    asyncio.run(run())
