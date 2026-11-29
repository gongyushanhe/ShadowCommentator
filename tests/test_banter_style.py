"""The production multimodal request must actually use personality style rules."""
import asyncio
import json
import time

import httpx
import numpy as np
import pytest

from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType, Frame
from shadowcommentator.events import GameEventDetector
from shadowcommentator.vision import LocalVisionEngine


def install_model(monkeypatch, requests):
    original = httpx.AsyncClient
    async def respond(request):
        requests.append(request)
        body = json.dumps({'e':'unknown','c':.7,'f':'人物站在火光旁',
                           't':'这出得加钱','s':'humor','b':''},ensure_ascii=False)
        return httpx.Response(200,json={'message':{'content':body},'done_reason':'stop'})
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',
                        lambda **kwargs: original(**kwargs,transport=httpx.MockTransport(respond)))


def frame(sequence=1):
    return Frame(np.zeros((90,160,3),np.uint8),time.monotonic(),sequence,'synthetic-style-test',False)


def test_combined_request_uses_selected_personality_and_varies_style_without_changing_image(monkeypatch):
    requests=[]
    install_model(monkeypatch,requests)
    async def scenario():
        friend=LocalVisionEngine(AppConfig(personality='损友',roast=85))
        await friend.analyze(frame())
        await friend.analyze(frame(2))
        await LocalVisionEngine(AppConfig(personality='温柔',roast=85)).analyze(frame(3))
        await LocalVisionEngine(AppConfig(personality='损友',roast=0)).analyze(frame(4))
    asyncio.run(scenario())
    payloads=[json.loads(request.content) for request in requests]
    rules=[payload['messages'][0]['content'] for payload in payloads]
    assert len(requests)==4
    assert '影之刃零' in rules[0] and '影视剧短梗' in rules[0]
    assert '允许偶尔' in rules[0] and '口头粗话' in rules[0]
    assert rules[0]!=rules[1]  # Pure style direction varies; no past model prose.
    assert '温暖轻松' in rules[2] and '允许偶尔说' not in rules[2]
    assert '不用粗话' in rules[3] and '允许偶尔说' not in rules[3]
    assert payloads[0]['messages'][1]['images']==payloads[1]['messages'][1]['images']
    assert all(payload['model']=='qwen3-vl:2b-instruct' and payload['options']['num_ctx']==4096
               and payload['options']['num_predict']==128 for payload in payloads)
    assert all(str(request.url)=='http://127.0.0.1:15000/api/chat' for request in requests)


def test_humorous_unknown_does_not_become_game_fact_or_knowledge(monkeypatch):
    requests=[]
    install_model(monkeypatch,requests)
    image=frame()
    analyzed=asyncio.run(LocalVisionEngine(AppConfig()).analyze(image))
    event=GameEventDetector().update(analyzed.observation,image)
    assert event.type==EventType.UNKNOWN and not event.confirmed and event.boss_id is None
    assert event.evidence==['人物站在火光旁']
    assert analyzed.comment.style=='humor'
    from shadowcommentator.contracts import Comment
    comment=Comment(analyzed.comment.text,analyzed.comment.style,event.type)
    director=CommentDirector(AppConfig(density=100))
    assert director.decide(comment,event=event,allow_unknown=True,grounded=True)['accepted']
    assert len(requests)==1  # No separate joke-generation request or fixed fallback.


@pytest.mark.parametrize('text,expected',[
    ('这出得加钱，我靠，这红光是啥鬼，我刚来就见了，真鬼影','这出得加钱'),
    ('这就算赢了吗？别急着庆祝，这只是一个夸张的演出笑话','这就算赢了吗？'),
])
def test_realistic_rambling_reply_is_shortened_without_discarding_observation(monkeypatch,text,expected):
    original=httpx.AsyncClient
    async def respond(request):
        return httpx.Response(200,json={'message':{'content':json.dumps(
            {'e':'unknown','c':.7,'f':'人物站在火光旁','t':text,'s':'roast','b':''},ensure_ascii=False)}})
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',
                        lambda **kwargs:original(**kwargs,transport=httpx.MockTransport(respond)))
    result=asyncio.run(LocalVisionEngine(AppConfig(personality='损友')).analyze(frame()))
    assert not result.parse_error and result.comment.text==expected
    assert result.observation.evidence==['人物站在火光旁']
