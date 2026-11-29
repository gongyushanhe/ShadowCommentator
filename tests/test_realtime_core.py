"""Deterministic tests of one-call analysis, visibility budgets and measured GPU hysteresis.

Mock HTTP/pixels are correctness tests, never real-game performance samples.
"""
import asyncio
from dataclasses import replace
import json
import time
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest

from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Comment, EventType as E, Frame, GameEvent
from shadowcommentator.events import GameEventDetector
from shadowcommentator.performance import PerformanceGovernor
from shadowcommentator.vision import LocalVisionEngine, VisionError


def frame(sequence=1,at=None,brightness=30):
    return Frame(np.full((900,1600,3),brightness,np.uint8),time.monotonic() if at is None else at,sequence,'synthetic-test',True)


def combined(**changes):
    return dict({'e':'unknown','c':.65,'f':'画面昏暗，环境有雾','t':'这气氛有点紧张啊','s':'tense','b':''},**changes)


def install_transport(monkeypatch,reply,requests=None,delay=0):
    actual=httpx.AsyncClient
    async def responder(request):
        if requests is not None:
            requests.append(request)
        await asyncio.sleep(delay)
        return httpx.Response(200,json={'message':{'content':reply},'done_reason':'stop','eval_duration':123,'load_duration':456})
    def client(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return actual(**kwargs,transport=httpx.MockTransport(responder))
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',client)


@pytest.mark.parametrize('edge',[768,896,1024])
def test_combined_one_request_one_encoding_long_edge_and_bounded_context(monkeypatch,edge):
    requests=[]
    # Python 3.11 Windows monotonic can have a ~15ms tick; use a larger real wait.
    install_transport(monkeypatch,json.dumps(combined(),ensure_ascii=False),requests,delay=.025)
    encodes=[]
    encode=cv2.imencode
    def count_encode(*args):
        encodes.append(args[1].shape)
        return encode(*args)
    monkeypatch.setattr('shadowcommentator.vision.engine.cv2.imencode',count_encode)
    engine=LocalVisionEngine(AppConfig(vision_long_edge=edge))
    counted=[]
    engine.on_request=counted.append
    result=asyncio.run(engine.analyze(frame(),context='历史资料'*1000))
    assert len(requests)==len(encodes)==len(counted)==1
    assert max(encodes[0][:2])==edge
    assert requests[0].url.port==15000 and requests[0].url.path=='/api/chat'
    payload=json.loads(requests[0].content)
    assert payload['model']=='qwen3-vl:2b-instruct'
    assert payload['keep_alive']=='10m'
    assert payload['options']['num_ctx']==4096 and payload['options']['num_predict']==128
    assert len(payload['messages'][-1]['content'])<=1800
    assert result.observation.event_type==E.UNKNOWN and result.observation.confidence==.65
    assert result.comment.text=='这气氛有点紧张啊' and not result.parse_error
    assert counted==[result.t1]
    assert result.t1<result.t2<=result.t3
    assert result.preprocess_seconds>=0
    assert engine.last_ollama_metrics['eval_duration']==123


@pytest.mark.parametrize('raw',[
    '{"e":"combat",',  # truncated JSON must stay distinguishable from semantic UNKNOWN
    json.dumps(combined(c=1.5)),
    json.dumps(combined(e='invented_boss')),
    json.dumps(combined(f=None)),
    json.dumps(combined(c=True)),
    json.dumps(combined(f='长'*41)),
    json.dumps({'e':'unknown'}),
    json.dumps(combined(unexpected='value')),
])
def test_bad_combined_json_reports_parse_error_without_fake_confidence(monkeypatch,raw):
    install_transport(monkeypatch,raw)
    result=asyncio.run(LocalVisionEngine(AppConfig()).analyze(frame()))
    assert result.parse_error
    assert result.observation.event_type==E.UNKNOWN
    assert result.observation.confidence==0 and not result.observation.evidence
    assert result.comment.text==''


def test_unknown_with_real_facts_keeps_model_confidence_and_no_boss_name(monkeypatch):
    install_transport(monkeypatch,json.dumps(combined(),ensure_ascii=False))
    analyzed=asyncio.run(LocalVisionEngine(AppConfig()).analyze(frame()))
    assert analyzed.observation.boss_id is None
    event=GameEventDetector().update(analyzed.observation,frame(2))
    assert not event.confirmed and event.type==E.UNKNOWN
    director=CommentDirector(AppConfig(density=100),rng=SimpleNamespace(random=lambda:0))
    comment=Comment(analyzed.comment.text,analyzed.comment.style,E.UNKNOWN)
    assert director.decide(comment,event=event,allow_unknown=True,grounded=True)['accepted']
    assert not director.accept(comment)  # old API deliberately still rejects UNKNOWN


def test_combined_stale_frame_never_calls_http(monkeypatch):
    requests=[]
    install_transport(monkeypatch,'{}',requests)
    result=asyncio.run(LocalVisionEngine(AppConfig()).analyze(frame(at=time.monotonic()-60)))
    assert not requests and '过期' in result.parse_error


def test_concurrent_requests_are_single_flight_and_cancel_releases_guard(monkeypatch):
    entered,release=asyncio.Event(),asyncio.Event()
    actual=httpx.AsyncClient
    async def responder(request):
        entered.set()
        await release.wait()
        return httpx.Response(200,json={'message':{'content':json.dumps(combined())}})
    def client(**kwargs): return actual(**kwargs,transport=httpx.MockTransport(responder))
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',client)
    async def scenario():
        engine=LocalVisionEngine(AppConfig())
        first=asyncio.create_task(engine.analyze(frame()))
        await entered.wait()
        with pytest.raises(VisionError,match='已有推理'):
            await engine.analyze(frame(2))
        first.cancel()
        await asyncio.gather(first,return_exceptions=True)
        assert not engine._busy.locked()
        release.set()
        assert not (await engine.analyze(frame(3))).parse_error
    asyncio.run(scenario())


def test_lightweight_pixel_change_is_trigger_only_and_debounces():
    detector=GameEventDetector()
    initial=detector.inspect_frame(frame(1,10,30))
    assert initial['triggered'] and initial['evidence_at']==10
    unchanged=detector.inspect_frame(frame(2,11,30))
    assert not unchanged['triggered']
    changed=detector.inspect_frame(frame(3,12,210))
    assert changed['triggered'] and changed['score']>0
    assert '等待模型' in changed['reason']
    assert 'event_type' not in changed and 'confidence' not in changed
    assert not detector.inspect_frame(frame(4,12.5,30))['triggered']


def ready_director(density=74):
    return CommentDirector(AppConfig(density=density),rng=SimpleNamespace(random=lambda:0))


def test_density74_has_state_cooldowns_and_cinematic_reduction():
    director=ready_director()
    assert 45<=director.cooldown_for(E.EXPLORING)<=60
    assert 15<=director.cooldown_for(E.COMBAT)<=25
    assert 10<=director.cooldown_for(E.BOSS_FIGHT)<=15
    assert director.cooldown_for(E.COMBAT,cinematic=True)>director.cooldown_for(E.EXPLORING)


def test_decision_does_not_consume_budget_until_visibility_and_ack_idempotent():
    director=ready_director(100)
    comment=Comment('眼前这段路看着挺险',event_type=E.EXPLORING,trace_id='ack-test')
    assert director.decide(comment)['accepted']
    assert not director._shown and not director._recent
    director.rollback(comment)
    assert director.decide(comment)['accepted']
    assert director.commit(comment)
    assert not director.commit(comment)
    assert len(director._shown)==1
    next_comment=replace(comment,text='另一条真正不同的评论',trace_id='new')
    decision=director.decide(next_comment)
    assert not decision['accepted'] and decision['reason']=='冷却中' and decision['cooldown_remaining']>0


@pytest.mark.parametrize('change,expected',[
    ({'text':''},'没有值得评论'),
    ({'expires_at':-1},'输出过期'),
    ({'event_type':E.UNKNOWN},'没有值得评论'),
    ({'event_type':E.PLAYER_DEATH},'置信度不足'),
])
def test_director_reports_filter_reasons(change,expected):
    comment=replace(Comment('保持一点耐心',event_type=E.EXPLORING),**change)
    decision=ready_director(100).decide(comment)
    assert not decision['accepted'] and expected in decision['reason']


def test_unknown_requires_grounding_min_confidence_and_nonempty_facts():
    director=ready_director(100)
    comment=Comment('有雾的地方气氛挺紧张',event_type=E.UNKNOWN)
    for confidence,facts in [(.34,['环境有雾']),(.7,[])]:
        event=GameEvent(E.UNKNOWN,confidence,False,facts)
        assert not director.decide(comment,event=event,allow_unknown=True,grounded=True)['accepted']


@pytest.mark.parametrize('kind',[E.COMBAT,E.EXPLORING,E.BOSS_FIGHT,E.PLAYER_HIT])
@pytest.mark.parametrize('confidence,facts',[(.65,[]),(.8,['  ']),(.34,['敌人出现在画面']),(.9,[None])])
def test_all_realtime_event_labels_require_facts_and_minimum_confidence(kind,confidence,facts):
    director=ready_director(100)
    comment=Comment('眼前这一段挺紧张',event_type=kind)
    event=GameEvent(kind,confidence,False,facts)
    decision=director.decide(comment,event=event,grounded=True)
    assert not decision['accepted'] and '置信度不足' in decision['reason']


def test_grounded_noncritical_event_can_speak_without_confirmed_history():
    director=ready_director(100)
    event=GameEvent(E.COMBAT,.65,False,['画面中出现多个敌人'])
    comment=Comment('这边人还挺多啊',event_type=E.COMBAT)
    assert director.decide(comment,event=event)['accepted']


def test_client_factory_skips_tls_initialization_only_for_http_loopback(monkeypatch):
    captured=[]
    actual=httpx.AsyncClient
    def factory(**kwargs):
        captured.append(kwargs)
        return actual(**kwargs,transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'done':True})))
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',factory)
    engine=LocalVisionEngine(AppConfig())
    asyncio.run(engine.unload())
    assert captured[-1]['verify'] is False
    assert captured[-1]['base_url']=='http://127.0.0.1:15000'
    assert captured[-1]['trust_env'] is False and captured[-1]['follow_redirects'] is False
    engine.base_url='https://127.0.0.1:15000'
    before=len(captured)
    with pytest.raises(ValueError): asyncio.run(engine.unload())
    assert len(captured)==before
    engine.base_url='http://example.com:15000'
    with pytest.raises(ValueError): asyncio.run(engine.unload())
    assert len(captured)==before


def test_rate_caps_dedup_and_zero_density():
    director=ready_director()
    now=time.monotonic()
    director._shown.extend([now-10,now-20,now-30])
    decision=director.decide(Comment('这地形看着挺有意思',event_type=E.COMBAT))
    assert decision['reason']=='发言频率上限'
    director._shown.clear()
    director._shown.extend(now-100-i*25 for i in range(15))
    assert director.decide(Comment('这地形看着挺有意思',event_type=E.COMBAT))['reason']=='发言频率上限'
    director._shown.clear()
    director._recent.append(director.normalize('这地形看着挺有意思'))
    assert director.decide(Comment('这地形看着挺有意思！',event_type=E.COMBAT))['reason']=='内容重复'
    director.config=AppConfig(density=0)
    assert '已关闭' in director.decide(Comment('不应发送'))['reason']


def test_confirmed_important_events_have_limited_cooldown_bypass(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.comments.director.time.monotonic',lambda:now[0])
    director=ready_director()
    event=GameEvent(E.PLAYER_DEATH,.95,True,['死亡文字'])
    for text in ['先歇口气吧','这次到此为止']:
        comment=Comment(text,event_type=E.PLAYER_DEATH)
        assert director.decide(comment,event=event)['accepted']
        director.commit(comment)
        now[0]+=3
    decision=director.decide(Comment('再来重新试一轮',event_type=E.PLAYER_DEATH),event=event)
    assert decision['reason']=='重要事件发言上限'


def fake_governor():
    governor=PerformanceGovernor()
    governor.close()
    state={'gpu':74,'memory':8.8}
    governor._handle=object()
    governor._nvml=SimpleNamespace(
        nvmlDeviceGetMemoryInfo=lambda _:SimpleNamespace(used=state['memory']*1024**3,total=16*1024**3),
        nvmlDeviceGetUtilizationRates=lambda _:SimpleNamespace(gpu=state['gpu']))
    return governor,state


def test_gpu74_does_not_throttle_and_burst_sampling_does_not_fake_sustained_load(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.performance.governor.time.monotonic',lambda:now[0])
    governor,state=fake_governor()
    for _ in range(10):
        stats=governor.sample()
    assert stats['interval_multiplier']==1 and not stats['gpu_warning']
    assert stats['game_fps'] is None
    state['gpu']=94
    for _ in range(10):
        assert not governor.sample()['gpu_protection']
    now[0]+=3.1
    assert governor.sample()['gpu_protection']
    state['gpu']=74
    governor.sample()
    now[0]+=4.9
    assert governor.sample()['gpu_protection']
    now[0]+=.2
    recovered=governor.sample()
    assert not recovered['gpu_protection'] and recovered['interval_multiplier']<2
    multiplier=governor.interval_multiplier
    for _ in range(20): governor.sample()
    assert governor.interval_multiplier==multiplier  # faster polling cannot speed recovery


def test_gpu_warning_85_and_real_game_fps_only(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.performance.governor.time.monotonic',lambda:now[0])
    governor,state=fake_governor()
    state['gpu']=87
    governor.sample()
    now[0]+=3.1
    stats=governor.sample()
    assert stats['gpu_warning'] and not stats['gpu_protection'] and stats['interval_multiplier']==1.25
    governor.update_game_performance(53,60)
    stats=governor.sample()
    assert stats['game_fps']==53 and stats['game_fps_drop_percent']>10
    assert stats['interval_multiplier']==2
    now[0]+=16
    assert governor.sample()['game_fps'] is None
    with pytest.raises(ValueError): governor.update_game_performance(float('nan'),60)
