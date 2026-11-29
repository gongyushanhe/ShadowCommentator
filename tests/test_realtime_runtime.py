import asyncio
import json
import time
from types import SimpleNamespace

import numpy as np

from shadowcommentator.app.diagnostics import LatencyLedger, distribution
from shadowcommentator.app.realtime import RealtimeScheduler
from shadowcommentator.contracts import AnalysisResult, CommentResponse, Frame, VisionObservation, EventType, Comment
from shadowcommentator.events import GameEventDetector
from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from test_runtime import make_runtime


def image_frame(t=None, sequence=1):
    return Frame(np.zeros((36,64,3),np.uint8),time.monotonic() if t is None else t,sequence,'test',True)


def test_latest_replaces_old_while_first_evidence_time_stays():
    scheduler=RealtimeScheduler()
    scheduler.offer(image_frame(10,1),{'triggered':True,'evidence_at':9.5})
    scheduler.offer(image_frame(11,2),{'triggered':True,'evidence_at':11})
    assert scheduler.take(busy=True,allowed=True,periodic_interval=8,minimum_interval=2,now=12) is None
    frame,evidence=scheduler.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=12)
    assert frame.sequence==2 and evidence==9.5 and scheduler.dropped==1
    assert scheduler.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=12) is None


def test_trigger_minimum_gap_and_periodic_fallback_are_independent():
    s=RealtimeScheduler()
    s.offer(image_frame(0),{'triggered':True})
    assert s.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=0)
    s.offer(image_frame(1,2),{'triggered':True})
    assert s.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=1) is None
    assert s.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=2)
    s.offer(image_frame(8,3),{'triggered':False})
    assert s.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=9) is None
    assert s.take(busy=False,allowed=True,periodic_interval=8,minimum_interval=2,now=10)


def test_ledger_requires_actual_t6_and_preserves_t0_evidence(tmp_path):
    ledger=LatencyLedger(tmp_path)
    trace=ledger.begin(image_frame(10),0,evidence_at=8,sample_kind='real_game')
    trace.update(t1=11,t2=13,t3=13.1,t4=13.2,t5=13.3)
    ledger.generated(trace,'评论')
    assert ledger.summary()['counts'].get('shown',0)==0
    assert ledger.finish(trace,'实际显示',shown_at=13.4,location={'device':'DISPLAY2'})
    assert not ledger.finish(trace,'实际显示',shown_at=14)
    record=ledger.records[-1]
    assert abs(record['end_to_end_seconds']-3.4)<1e-8
    assert abs(record['evidence_to_visible_seconds']-5.4)<1e-8
    assert record['model_seconds']==2
    assert record['comment_generation_seconds'] is None
    assert ledger.summary()['counts']['shown']==1
    assert not ledger.summary()['target_pass']  # One sample never pretends to satisfy >=30.
    assert len((tmp_path/'latency-v4.jsonl').read_text(encoding='utf-8').splitlines())==1


def test_failed_generated_comments_never_enter_latency_percentiles(tmp_path):
    ledger=LatencyLedger(tmp_path)
    trace=ledger.begin(image_frame(),0)
    ledger.generated(trace,'已生成但未显示')
    ledger.finish(trace,'覆盖层提交失败')
    summary=ledger.summary()
    assert summary['counts']['generated']==1 and summary['counts']['filtered']==1
    assert summary['latency']['count']==0 and summary['latency']['p95'] is None


def test_synthetic_and_real_cohorts_are_never_mixed(tmp_path):
    ledger=LatencyLedger(tmp_path)
    for kind,delay in [('synthetic',1),('real_game',7)]:
        trace=ledger.begin(image_frame(10),0,sample_kind=kind)
        trace['t5']=10.5
        ledger.finish(trace,'实际显示',shown_at=10+delay)
    assert ledger.summary('real_game')['latency']['p95']==7
    assert distribution([])['p50'] is None


def runtime_combined(tmp_path,observation,comment):
    runtime,records,emissions=make_runtime(AppConfig(density=100))
    runtime.ledger=LatencyLedger(tmp_path)
    runtime.detector=GameEventDetector()
    runtime.governor.record_inference=lambda x:None
    runtime.director=CommentDirector(runtime.config,rng=SimpleNamespace(random=lambda:0))
    async def analyze(frame,context=''):
        now=time.monotonic()
        return AnalysisResult(observation,comment,now,now,now)
    runtime.vision=SimpleNamespace(analyze=analyze,last_ollama_metrics={})
    return runtime,records,emissions


def test_grounded_unknown_speaks_without_confirmed_history_and_commits_after_ack(tmp_path):
    async def case():
        observation=VisionObservation(event_type=EventType.UNKNOWN,confidence=.65,evidence=['昏暗场景可见'],summary='昏暗场景')
        r,records,emissions=runtime_combined(tmp_path,observation,CommentResponse(text='这里看着有点紧张。'))
        await r._analyze(image_frame(),0)
        assert len(r.pending_comments)==1
        assert not r.director._shown
        comment,trace=next(iter(r.pending_comments.values()))
        await r._command('comment_submitted',{'trace_id':comment.trace_id,'at':time.monotonic()})
        await r._command('comment_visible',{'trace_id':comment.trace_id,'at':time.monotonic(),'location':{'device':'test'}})
        assert r.ledger.summary()['counts']['shown']==1 and len(r.director._shown)==1
        # Fake memory records the supplied event, whose production gate rejects UNKNOWN.
        assert not records[0].confirmed and records[0].type==EventType.UNKNOWN
    asyncio.run(case())


def test_combined_stale_result_is_not_emitted(tmp_path):
    async def case():
        obs=VisionObservation(event_type=EventType.EXPLORING,confidence=.9,evidence=['场景'])
        r,records,emissions=runtime_combined(tmp_path,obs,CommentResponse(text='随便看看。'))
        original=r.vision.analyze
        async def delayed(frame,context=''):
            result=await original(frame,context)
            r.generation+=1
            return result
        r.vision.analyze=delayed
        await r._analyze(image_frame(),0)
        assert not records and not r.pending_comments
        assert r.ledger.summary()['counts']['expired']==1
    asyncio.run(case())


def test_single_flight_scheduler_does_not_start_while_occupied():
    s=RealtimeScheduler()
    for seq in range(50):
        s.offer(image_frame(float(seq),seq),{'triggered':True,'evidence_at':float(seq)})
        assert s.take(busy=True,allowed=True,periodic_interval=1,minimum_interval=.5,now=100) is None
    candidate=s.take(busy=False,allowed=True,periodic_interval=1,minimum_interval=.5,now=100)
    assert candidate[0].sequence==49 and s.latest is None


def test_only_one_unacknowledged_auto_comment_can_wait(tmp_path):
    async def case():
        obs=VisionObservation(event_type=EventType.EXPLORING,confidence=.9,evidence=['场景'])
        r,records,emissions=runtime_combined(tmp_path,obs,CommentResponse(text='慢慢探索。'))
        await r._analyze(image_frame(),0)
        await r._analyze(image_frame(sequence=2),0)
        assert len(r.pending_comments)==1
        assert r.ledger.summary()['reasons']['覆盖层等待确认']==1
    asyncio.run(case())


def test_ack_without_submit_never_commits_or_writes_comment_history(tmp_path):
    async def case():
        obs=VisionObservation(event_type=EventType.EXPLORING,confidence=.9,evidence=['场景'])
        r,records,emissions=runtime_combined(tmp_path,obs,CommentResponse(text='慢慢探索。'))
        await r._analyze(image_frame(),0)
        comment,trace=next(iter(r.pending_comments.values()))
        await r._command('comment_visible',{'trace_id':comment.trace_id,'at':time.monotonic(),'location':{}})
        assert r.ledger.summary()['counts'].get('shown',0)==0
        assert not r.director._shown
        assert not any(isinstance(value,Comment) for value in records)
    asyncio.run(case())


def test_semantic_combat_label_cannot_bypass_missing_visible_facts(tmp_path):
    async def case():
        obs=VisionObservation(event_type=EventType.COMBAT,confidence=.65,evidence=[])
        r,records,emissions=runtime_combined(tmp_path,obs,CommentResponse(text='战斗很激烈。'))
        frame=image_frame()
        from dataclasses import replace
        frame=replace(frame,simulated=False)
        await r._analyze(frame,0)
        assert not r.pending_comments and r.why_silent=='置信度不足'
    asyncio.run(case())


def test_protection_rest_applies_after_slow_inference_finishes():
    r,_,_=make_runtime()
    r.governor.interval_multiplier=2
    r.last_analysis_finished=100
    assert not r.inference_ready(101)
    assert r.inference_ready(102)
    r.governor.interval_multiplier=1
    assert r.inference_ready(100)


def test_request_failure_without_candidate_is_not_a_filtered_comment(tmp_path):
    ledger=LatencyLedger(tmp_path)
    trace=ledger.begin(image_frame(),0)
    ledger.finish(trace,'模型请求失败')
    counts=ledger.summary()['counts']
    assert counts.get('filtered',0)==0 and counts['not_shown_attempts']==1


def test_critical_event_preserves_first_semantic_evidence_frame():
    d=GameEventDetector()
    obs=VisionObservation(event_type=EventType.PLAYER_DEATH,confidence=.95,evidence=['死亡重试文字'])
    first=d.update(obs,image_frame(10,1))
    second=d.update(obs,image_frame(12,2))
    assert not first.confirmed and second.confirmed
    assert second.occurred_at==12 and second.first_evidence_at==10


def test_runtime_real_encoder_respects_1024_and_only_caps_when_protected(tmp_path,monkeypatch):
    import cv2
    from shadowcommentator.vision import LocalVisionEngine
    config=AppConfig(vision_long_edge=1024,density=100)
    r,records,emissions=make_runtime(config)
    r.ledger=LatencyLedger(tmp_path)
    r.detector=GameEventDetector()
    r.director=CommentDirector(config,rng=SimpleNamespace(random=lambda:0))
    r.governor.record_inference=lambda seconds:None
    r.governor.resolution=(960,540)
    r.governor.vision_edge_limit=None
    engine=LocalVisionEngine(config)
    async def chat(*args,**kwargs):
        return json.dumps({'e':'unknown','c':.7,'f':'场景可见','t':'慢慢探索。','s':'normal','b':''})
    engine._chat=chat
    r.vision=engine
    original=cv2.imencode
    shapes=[]
    def encode(extension,image,*args,**kwargs):
        shapes.append(image.shape[:2])
        return original(extension,image,*args,**kwargs)
    monkeypatch.setattr(cv2,'imencode',encode)
    async def case():
        frame=Frame(np.zeros((1080,1920,3),np.uint8),time.monotonic(),1,'test',True)
        await r._analyze(frame,0)
        assert shapes[-1]==(576,1024)
        r.governor.vision_edge_limit=640
        await r._analyze(Frame(frame.image,time.monotonic(),2,'test',True),0)
        assert shapes[-1]==(360,640)
    asyncio.run(case())
