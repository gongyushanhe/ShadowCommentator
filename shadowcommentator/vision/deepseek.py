"""DeepSeek Flash multimodal backend. No requests occur during warmup."""
import asyncio
from dataclasses import replace
import json
import re
import time

import cv2
import httpx

from .engine import LocalVisionEngine, VisionError
from ..contracts import GroundedComment


def _first_comment_text(raw: str) -> bool:
    """Recognize a nonempty prefix of the top-level t JSON string, including escapes.

    A partial escape is not counted until it can be decoded; malformed JSON is
    still rejected by the complete-response validator.
    """
    i, depth, expecting_key = 0, 0, False
    while i < len(raw):
        ch = raw[i]
        if ch == '{':
            depth += 1
            expecting_key = depth == 1
            i += 1
        elif ch == '}':
            depth -= 1
            i += 1
        elif ch == ',' and depth == 1:
            expecting_key = True
            i += 1
        elif ch == '"':
            start = i
            i += 1
            escaped = False
            while i < len(raw):
                c = raw[i]
                if escaped:
                    escaped = False
                elif c == '\\':
                    escaped = True
                elif c == '"':
                    break
                i += 1
            if i >= len(raw):
                return False
            try:
                key = json.loads(raw[start:i + 1])
            except ValueError:
                return False
            i += 1
            if depth == 1 and expecting_key:
                expecting_key = False
                while i < len(raw) and raw[i].isspace(): i += 1
                if i >= len(raw) or raw[i] != ':': return False
                i += 1
                while i < len(raw) and raw[i].isspace(): i += 1
                if key == 't' and i < len(raw) and raw[i] == '"':
                    start = i
                    i += 1
                    escaped = False
                    while i < len(raw):
                        c = raw[i]
                        if not escaped and c == '"': break
                        if escaped: escaped = False
                        elif c == '\\': escaped = True
                        i += 1
                    prefix = raw[start:i]
                    for end in range(2, len(prefix) + 1):
                        try:
                            if json.loads(prefix[:end] + '"').strip(): return True
                        except ValueError:
                            continue
                    return False
        else:
            i += 1
    return False


class DeepSeekVisionProvider(LocalVisionEngine):
    """Single-flight cloud provider with an explicitly managed reusable client.

    Call warmup() from the owning asyncio loop, not the GUI thread; aclose()
    on that loop when the provider is retired. No implicit retry is made.
    """
    def __init__(self, config, *, api_key, streaming=True, image_long_edge=960,
                 client_factory=None, before_request=None):
        super().__init__(config)
        if image_long_edge not in (800, 960, 1080, 1280):
            raise ValueError('图片长边须为 800、960、1080 或 1280')
        self.api_key = api_key.strip()
        self.streaming = bool(streaming)
        self.image_long_edge = image_long_edge
        self._http = None
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(
            base_url='https://api.deepseek.com', timeout=httpx.Timeout(self.config.request_timeout, connect=8),
            follow_redirects=False, trust_env=False))
        self._warm_lock = asyncio.Lock()
        self.last_usage = None
        self.last_stream_timings = {}
        # Synchronous authorization/snapshot check, immediately before dispatch.
        self.before_request = before_request

    async def warmup(self):
        async with self._warm_lock:
            if self._http is None:
                # SSL context creation can take seconds on Windows.
                self._http = await asyncio.to_thread(self._client_factory)

    async def aclose(self):
        async with self._warm_lock:
            client, self._http = self._http, None
            if client is not None:
                await client.aclose()
        self.api_key = ''

    def set_api_key(self, api_key):
        self.api_key = api_key.strip()

    async def check(self):
        # This is a local readiness check, not a paid connection test.
        if not self.api_key:
            return {'ok': False, 'connected': False, 'message': '请先输入 DeepSeek API Key', 'models': []}
        try:
            await self.warmup()
            return {'ok': True, 'connected': False, 'message': '客户端已准备，尚未验证云端连接', 'models': ['deepseek-flash']}
        except Exception:
            return {'ok': False, 'connected': False, 'message': 'DeepSeek 客户端初始化失败', 'models': []}

    async def unload(self):
        # Cloud mode must never unload or contact the user's Ollama service.
        return None

    async def observe(self, *args, **kwargs):
        raise VisionError('云端模式仅支持单次图片合并分析')

    async def generate(self, *args, **kwargs):
        raise VisionError('云端模式仅支持单次图片合并分析')

    def _prepare_image(self, image):
        height, width = image.shape[:2]
        scale = min(1.0, self.image_long_edge / max(height, width))
        result = (cv2.resize(image, (max(1, round(width*scale)), max(1, round(height*scale))),
                             interpolation=cv2.INTER_AREA) if scale < 1 else image)
        self.last_preprocess = {'focus': 'full', 'source_shape': list(image.shape), 'output_shape': list(result.shape)}
        return result

    def _focus_prompt(self):
        return ''

    def _encode_frame(self, frame):
        result = super()._encode_frame(frame)
        self.last_preprocess_finished = time.monotonic()
        return result

    async def analyze(self, frame, context=''):
        # The inherited age guard must run after potentially slow warmup.
        await self.warmup()
        self._frame_captured_at = frame.captured_at
        return await super().analyze(frame, context)

    async def analyze_batch(self, frame, context='', limit=3):
        # Cloud mode generates no more than one candidate per image.
        result = await self.analyze(frame, context)
        candidates = ()
        if result.comment.text and result.observation.evidence:
            candidates = (GroundedComment(result.comment.text, result.comment.style, 0),)
        return replace(result, candidates=candidates)

    async def _chat(self, messages, schema, *, max_tokens=None):
        if not self.api_key:
            raise VisionError('未输入 DeepSeek API Key')
        if not self._busy.acquire(blocking=False):
            raise VisionError('已有推理请求在运行')
        self.last_timings = {'t1': None, 't2': None}
        self.last_stream_timings = {'first_json': None, 'first_comment': None, 'complete': None}
        self.last_usage = None
        self.last_done_reason = ''
        self.last_response_chars = 0
        try:
            await self.warmup()
            if getattr(self, '_frame_captured_at', None) is not None and time.monotonic() - self._frame_captured_at >= self.config.frame_max_age:
                raise VisionError('截图已过期，未请求 DeepSeek')
            outgoing = []
            for message in messages:
                content = message.get('content', '')
                images = message.get('images', [])
                if images:
                    content = [{'type': 'text', 'text': content}] + [
                        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + image}}
                        for image in images]
                outgoing.append({'role': message['role'], 'content': content})
            payload = {'model': 'deepseek-flash', 'messages': outgoing,
                       'thinking': {'type': 'disabled'}, 'stream': self.streaming,
                       'response_format': {'type': 'json_object'},
                       'max_tokens': max_tokens or 160}
            if self.streaming:
                payload['stream_options'] = {'include_usage': True}
            if self.before_request:
                self.before_request()
            started = time.monotonic()
            self.last_timings['t1'] = started
            self.calls.append(started)
            if self.on_request: self.on_request(started)
            headers = {'Authorization': 'Bearer ' + self.api_key}
            async with asyncio.timeout(self.config.request_timeout), self._http.stream('POST', '/chat/completions', json=payload, headers=headers) as response:
                if response.status_code >= 400:
                    raise VisionError(f'DeepSeek API HTTP {response.status_code}；请检查密钥、余额或网络状态')
                if self.streaming:
                    parts = []
                    done = False
                    async for line in response.aiter_lines():
                        if not line.startswith('data:'): continue
                        data = line[5:].strip()
                        if data == '[DONE]':
                            done = True
                            break
                        if not data: continue
                        chunk = json.loads(data)
                        if chunk.get('error'): raise VisionError('DeepSeek 流式响应报告错误')
                        if chunk.get('usage') is not None: self.last_usage = chunk['usage']
                        for choice in chunk.get('choices') or []:
                            value = (choice.get('delta') or {}).get('content')
                            if isinstance(value, str) and value:
                                now = time.monotonic()
                                if self.last_stream_timings['first_json'] is None:
                                    self.last_stream_timings['first_json'] = now
                                parts.append(value)
                                if self.last_stream_timings['first_comment'] is None and _first_comment_text(''.join(parts)):
                                    self.last_stream_timings['first_comment'] = now
                            if choice.get('finish_reason') is not None:
                                self.last_done_reason = choice['finish_reason']
                    if not done: raise VisionError('DeepSeek 流式响应中断')
                    text = ''.join(parts)
                else:
                    body = json.loads(await response.aread())
                    self.last_usage = body.get('usage')
                    choices = body.get('choices') or []
                    if not choices: raise VisionError('DeepSeek 未返回结果')
                    self.last_done_reason = choices[0].get('finish_reason') or ''
                    text = (choices[0].get('message') or {}).get('content')
            end = time.monotonic()
            self.last_timings['t2'] = end
            self.last_stream_timings['complete'] = end
            if self.last_done_reason != 'stop':
                raise VisionError('DeepSeek 响应不完整或被截断')
            if not isinstance(text, str) or not text.strip():
                raise VisionError('DeepSeek 返回空正文')
            self.last_response_chars = len(text)
            return text
        except VisionError:
            raise
        except TimeoutError:
            raise VisionError('DeepSeek 请求达到总时限，已停止等待；服务端是否已计费未知') from None
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            # Do not include third-party exception text: it can contain credentials or content.
            raise VisionError(f'DeepSeek 请求或响应失败：{type(exc).__name__}') from None
        finally:
            t1, t2 = self.last_timings.get('t1'), self.last_timings.get('t2')
            self.last_inference_ms = ((t2 or time.monotonic()) - t1) * 1000 if t1 is not None else 0
            self._busy.release()
