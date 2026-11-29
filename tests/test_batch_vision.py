"""Fact/comment pairs and focus preprocessing; no real model calls."""
import asyncio
import base64
import json
import time
import cv2
import httpx
import numpy as np
import pytest
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Frame
from shadowcommentator.personality import PersonalityEngine
from shadowcommentator.vision import LocalVisionEngine

HTTP_CLIENT_CLASS=httpx.AsyncClient


def payload(**updates):
    result={'e':'unknown','c':.7,'b':'','a':[
        {'f':'人物旁边有火光','t':'这火真抢镜','s':'humor'},
        {'f':'石板路可见','t':'石路看着硌脚','s':'roast'},
        {'f':'界面有圆形图标','t':'这图标还挺亮','s':'normal'}]}
    result.update(updates)
    return result


def frame(image=None):
    return Frame(np.zeros((1080,1920,3),np.uint8) if image is None else image,time.monotonic(),1,'test',True)


def mock_http(monkeypatch,data,requests):
    actual=HTTP_CLIENT_CLASS
    async def respond(request):
        requests.append(request)
        return httpx.Response(200,json={'message':{'content':data if isinstance(data,str) else json.dumps(data,ensure_ascii=False)},'done_reason':'stop'})
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',lambda **kwargs:actual(**kwargs,transport=httpx.MockTransport(respond)))


@pytest.mark.parametrize('limit,budget',[(1,128),(2,160),(3,192),(8,192)])
def test_batch_is_one_request_one_jpeg_and_preserves_config(monkeypatch,limit,budget):
    requests=[]
    data=payload(); data['a']=data['a'][:min(limit,3)]
    mock_http(monkeypatch,data,requests)
    engine=LocalVisionEngine(AppConfig())
    counts=[]; engine.on_request=counts.append
    encodes=[]; original=cv2.imencode
    def encode(*args):
        encodes.append(args[1].shape)
        return original(*args)
    monkeypatch.setattr('shadowcommentator.vision.engine.cv2.imencode',encode)
    result=asyncio.run(engine.analyze_batch(frame(),limit=limit))
    assert not result.parse_error and len(result.candidates)==min(limit,3)
    assert len(requests)==len(counts)==len(encodes)==1
    request=json.loads(requests[0].content)
    assert request['options']['num_predict']==budget and request['options']['num_ctx']==4096
    assert request['model']=='qwen3-vl:2b-instruct' and requests[0].url.port==15000
    assert engine.config.max_tokens==128 and result.comment.text==result.candidates[0].text
    for candidate,raw in zip(result.candidates,data['a']):
        assert result.observation.evidence[candidate.fact_index]==raw['f']


@pytest.mark.parametrize('bad',[
    {'f':'','t':'瞎凑一条','s':'humor'},
    {'f':'很长的事实'*5,'t':'瞎凑一条','s':'humor'},
    {'f':'火光可见','t':'','s':'normal'},
    {'f':'火光可见','t':'很长'*11,'s':'normal'},
    {'f':'火光可见','t':'这火真抢镜','s':'invalid'},
    {'t':'旧索引协议','s':'normal','r':0},
])
def test_partial_rejection_does_not_drop_other_grounded_candidate(monkeypatch,bad):
    requests=[]
    mock_http(monkeypatch,payload(a=[bad,{'f':'石路可见','t':'石路看着硌脚','s':'humor'}]),requests)
    engine=LocalVisionEngine(AppConfig())
    result=asyncio.run(engine.analyze_batch(frame()))
    assert not result.parse_error and len(result.candidates)==1
    assert result.candidates[0].text=='石路看着硌脚'
    assert engine.last_candidate_rejections[0]['index']==0


@pytest.mark.parametrize('raw',[
    '{"e":"combat",',payload(c=True),payload(c='0.9'),payload(c=None),payload(c=2),payload(a='not array'),payload(b='自造Boss'),
])
def test_invalid_protocol_or_confidence_never_becomes_trusted(monkeypatch,raw):
    requests=[]; mock_http(monkeypatch,raw,requests)
    result=asyncio.run(LocalVisionEngine(AppConfig()).analyze_batch(frame()))
    assert result.parse_error and not result.candidates and result.observation.confidence==0


def test_missing_confidence_and_real_zero_are_different(monkeypatch):
    requests=[]; data=payload(); data.pop('c'); mock_http(monkeypatch,data,requests)
    missing=asyncio.run(LocalVisionEngine(AppConfig()).analyze_batch(frame()))
    assert missing.parse_error
    requests=[]; mock_http(monkeypatch,payload(c=0),requests)
    zero=asyncio.run(LocalVisionEngine(AppConfig()).analyze_batch(frame()))
    assert not zero.parse_error and zero.observation.confidence==0


def test_duplicate_candidate_fact_mapping_and_no_filler(monkeypatch):
    requests=[]
    mock_http(monkeypatch,payload(a=[{'f':'火焰可见','t':'这火真抢镜','s':'humor'},
        {'f':'火焰可见','t':'这火真抢镜！','s':'roast'}]),requests)
    engine=LocalVisionEngine(AppConfig()); result=asyncio.run(engine.analyze_batch(frame()))
    assert len(result.candidates)==1 and result.observation.evidence==['火焰可见']
    assert engine.last_candidate_rejections
    requests=[]; mock_http(monkeypatch,payload(a=[]),requests)
    empty=asyncio.run(LocalVisionEngine(AppConfig()).analyze_batch(frame()))
    assert not empty.candidates and not empty.comment.text


@pytest.mark.parametrize('shape',[(1080,1920,3),(900,500,3),(2,1,3)])
def test_action_same_time_inset_preserves_source_and_shape(monkeypatch,shape):
    requests=[]; mock_http(monkeypatch,payload(),requests)
    image=np.full(shape,70,np.uint8); before=image.copy()
    engine=LocalVisionEngine(AppConfig(vision_focus='action'))
    asyncio.run(engine.analyze_batch(frame(image)))
    assert np.array_equal(image,before)
    messages=json.loads(requests[0].content)['messages']
    decoded=cv2.imdecode(np.frombuffer(base64.b64decode(messages[-1]['images'][0]),np.uint8),1)
    assert decoded.shape==(504,896,3) and engine.config.roi is None
    assert '不是不同时间' in messages[0]['content']
    left,top,right,bottom=engine.last_preprocess['center_crop_pixels']
    assert 0<=left<right<=shape[1] and 0<=top<bottom<=shape[0]


def test_full_and_single_call_compatibility_and_no_example_lines(monkeypatch):
    requests=[]; mock_http(monkeypatch,{'e':'unknown','c':.7,'f':'人物可见','t':'这边挺热闹','s':'humor','b':''},requests)
    engine=LocalVisionEngine(AppConfig())
    result=asyncio.run(engine.analyze(frame()))
    assert not result.parse_error and not result.candidates
    assert json.loads(requests[0].content)['options']['num_predict']==128
    forbidden=('这出得加钱','你过来啊','还有谁，先排队','这叫战术安排','高手，收着点演','这班谁爱上谁上')
    for index in range(6):
        assert not any(text in PersonalityEngine(AppConfig()).style_prompt(variation=index) for text in forbidden)
