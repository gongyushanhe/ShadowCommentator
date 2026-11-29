"""Bounded batch lifecycle and independent visible ACKs; fake in-memory inference."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import numpy as np
import pytest
from shadowcommentator.app.diagnostics import LatencyLedger
from shadowcommentator.app.runtime import Runtime
from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import AnalysisResult, Comment, CommentResponse, EventType as E, Frame, GroundedComment, VisionObservation
from shadowcommentator.events import GameEventDetector


def setup_runtime(tmp_path,monkeypatch,*,confidence=.7,kind=E.COMBAT,hold_after=False,delay=1):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.app.runtime.time.monotonic',lambda:now[0])
    emissions=[]; events=[]; comments=[]; calls=[]; durations=[]
    signals=SimpleNamespace(status=SimpleNamespace(emit=emissions.append),comment=SimpleNamespace(emit=emissions.append))
    runtime=Runtime(AppConfig(density=100,target_visible=5),tmp_path,signals)
    runtime.capture=SimpleNamespace(running=True,stop=lambda:None)
    runtime.governor=SimpleNamespace(allow_inference=True,interval_multiplier=1,record_inference=durations.append)
    runtime.memory=SimpleNamespace(context=lambda:'',record_event=events.append,record_comment=comments.append)
    runtime.detector=GameEventDetector()
    runtime.director=CommentDirector(runtime.config,rng=SimpleNamespace(random=lambda:0))
    runtime.ledger=LatencyLedger(tmp_path)
    runtime.model_ready=True
    runtime.overlay_snapshot={'active':0,'visible':0,'pending':0,'capacity':12,'next_exit_seconds':None,'measured_at':now[0]}
    facts=['人物旁火光可见','石板路可见','圆形图标可见']
    candidates=(GroundedComment('这火真抢镜','humor',0),GroundedComment('石路看着硌脚','roast',1),GroundedComment('这图标还挺亮','normal',2))
    async def analyze(frame,context='',limit=3):
        calls.append((frame,limit,context)); t1=now[0]; now[0]+=delay
        if hold_after: runtime.governor.allow_inference=False
        return AnalysisResult(VisionObservation(event_type=kind,confidence=confidence,evidence=facts),CommentResponse(),t1,now[0],now[0],candidates=candidates[:limit])
    runtime.vision=SimpleNamespace(analyze_batch=analyze,last_ollama_metrics={})
    frame=Frame(np.zeros((36,64,3),np.uint8),1000.0,1,'test',False)
    return runtime,now,frame,events,comments,calls,durations,emissions


def fresh_snapshot(runtime,now,active=0,visible=0,capacity=12,pending=0,eta=None):
    runtime.overlay_snapshot={'active':active,'visible':visible,'pending':pending,'capacity':capacity,
        'next_exit_seconds':eta,'measured_at':now}


async def ack(runtime,now):
    comment,trace=next(iter(runtime.pending_comments.values()))
    await runtime._command('comment_submitted',{'trace_id':comment.trace_id,'at':now[0]})
    now[0]+=.05
    await runtime._command('comment_visible',{'trace_id':comment.trace_id,'at':now[0],'location':{'device':'fake-test'}})
    return trace


def test_one_inference_two_independent_acks_events_once_and_comments_per_ack(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,events,comments,calls,durations,_=setup_runtime(tmp_path,monkeypatch)
        await r._analyze(frame,0)
        assert len(calls)==len(durations)==len(events)==1
        assert len(r.pending_comments)==1 and len(r.candidate_queue)==1
        all_traces=[next(iter(r.pending_comments.values()))[1]]+[item[1] for item in r.candidate_queue]
        assert len({t['trace_id'] for t in all_traces})==2
        assert len({t['inference_id'] for t in all_traces})==1
        assert len({t['t1'] for t in all_traces})==1
        assert not comments and not r.director._shown
        await ack(r,now)
        assert len(comments)==1 and len(r.director._shown)==1
        now[0]+=1.1; fresh_snapshot(r,now[0],active=1,visible=1)
        r._drain_batch(now[0]); await ack(r,now)
        assert len(comments)==2 and len(events)==1 and len(calls)==1
        summary=r.ledger.summary()
        assert summary['counts']['shown']==2 and summary['unique_inferences']==1
        assert summary['model_latency']['count']==1
    asyncio.run(scenario())


@pytest.mark.parametrize('hold_after',[False,True])
def test_hold_blocks_new_call_but_allows_completed_safe_candidates(tmp_path,monkeypatch,hold_after):
    async def scenario():
        r,_,frame,_,_,calls,_,_=setup_runtime(tmp_path,monkeypatch,hold_after=hold_after)
        if not hold_after: r.governor.allow_inference=False
        await r._analyze(frame,0)
        assert len(calls)==(1 if hold_after else 0)
        assert bool(r.pending_comments)==hold_after
    asyncio.run(scenario())


def test_stale_batch_never_emits_or_records_event_and_leaves_no_trace(tmp_path,monkeypatch):
    async def scenario():
        r,_,frame,events,comments,calls,_,_=setup_runtime(tmp_path,monkeypatch,delay=13)
        await r._analyze(frame,0)
        assert not r.pending_comments and not r.candidate_queue and not events and not comments
        assert len(calls)==1 and not r.ledger.pending
        assert r.ledger.summary()['counts']['expired']==2
    asyncio.run(scenario())


@pytest.mark.parametrize('confidence',[0,.34])
def test_low_confidence_is_not_promoted_for_quantity(tmp_path,monkeypatch,confidence):
    async def scenario():
        r,_,frame,events,_,_,_,_=setup_runtime(tmp_path,monkeypatch,confidence=confidence)
        await r._analyze(frame,0)
        assert r.current_event.confidence==confidence
        assert not r.pending_comments and not r.candidate_queue
        assert all(not event.confirmed for event in events)
    asyncio.run(scenario())


def test_epoch_and_cancel_clear_queued_and_unacknowledged_work(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,_,comments,_,_,_=setup_runtime(tmp_path,monkeypatch)
        await r._analyze(frame,0)
        pending=next(iter(r.pending_comments))
        r.invalidate_results()
        assert not r.candidate_queue and not r.pending_comments and not r.ledger.pending
        await r._command('comment_visible',{'trace_id':pending,'at':now[0],'location':{}})
        assert not comments and not r.director._shown
        await r._cancel_analysis()
    asyncio.run(scenario())


def test_preentry_active_objects_capacity_and_stale_snapshots_control_demand(tmp_path,monkeypatch):
    r,now,_,_,_,_,_,_=setup_runtime(tmp_path,monkeypatch)
    fresh_snapshot(r,now[0],active=5,visible=0,pending=5)
    assert r._batch_demand(now[0])==0  # Already in the overlay, not a missing candidate.
    fresh_snapshot(r,now[0],active=5,visible=5,eta=1)
    assert r._batch_demand(now[0])==2  # Bounded lead-in reserve, not unlimited filling.
    fresh_snapshot(r,now[0],active=0,capacity=3)
    assert r._batch_demand(now[0])==2
    r.why_silent='冷却中'
    assert '显示上限3低于目标5' in r._batch_status({},now[0])['shortfall_reason']
    now[0]+=3
    assert r._batch_demand(now[0])==0


def test_failed_or_missing_submit_ack_does_not_consume_budget(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,_,comments,_,_,_=setup_runtime(tmp_path,monkeypatch)
        await r._analyze(frame,0)
        comment,_=next(iter(r.pending_comments.values()))
        await r._command('comment_failed',{'trace_id':comment.trace_id,'reason':'覆盖层提交失败'})
        assert not comments and not r.director._shown
        now[0]+=1.1; fresh_snapshot(r,now[0]); r._drain_batch(now[0])
        comment,_=next(iter(r.pending_comments.values()))
        await r._command('comment_visible',{'trace_id':comment.trace_id,'at':now[0],'location':{}})
        assert not comments and not r.director._shown
    asyncio.run(scenario())


def test_important_unconfirmed_cannot_claim_batch_quantity(tmp_path,monkeypatch):
    async def scenario():
        r,_,frame,_,_,_,_,_=setup_runtime(tmp_path,monkeypatch,confidence=.95,kind=E.PLAYER_DEATH)
        await r._analyze(frame,0)
        assert not r.pending_comments and not r.candidate_queue
    asyncio.run(scenario())


def test_forked_exception_retires_owned_traces_and_does_not_leave_orphans(tmp_path,monkeypatch):
    async def scenario():
        r,_,frame,_,_,_,_,_=setup_runtime(tmp_path,monkeypatch)
        r.detector.update=lambda *args: (_ for _ in ()).throw(RuntimeError('injected test failure'))
        await r._analyze(frame,0)
        assert not r.ledger.pending and not r.candidate_queue and not r.pending_comments
        assert len(r.ledger.records)==2
    asyncio.run(scenario())


def test_two_frame_confirmed_important_event_admits_only_one_candidate_per_inference(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,_,_,calls,_,_=setup_runtime(tmp_path,monkeypatch,confidence=.95,kind=E.PLAYER_DEATH)
        original=r.vision.analyze_batch
        async def death_batch(*args,**kwargs):
            result=await original(*args,**kwargs)
            return replace(result,observation=result.observation.model_copy(update={
                'evidence':['死亡重试文字','死亡界面文字','出现复活提示']}))
        r.vision.analyze_batch=death_batch
        await r._analyze(frame,0)
        assert not r.current_event.confirmed and not r.pending_comments
        fresh_snapshot(r,now[0])
        await r._analyze(replace(frame,captured_at=now[0],sequence=2),0)
        assert r.current_event.confirmed and len(calls)==2
        assert len(r.pending_comments)==1 and not r.candidate_queue
        assert r.ledger.summary()['reasons']['同次重要事件只显示1条']==1
    asyncio.run(scenario())


@pytest.mark.parametrize('state,expected',[('stop','尚未开始观察'),('hold','实测显存14.9'),('paused','已关闭或暂停'),('unconnected','模型尚未连接')])
def test_shortfall_status_and_internal_reason_use_same_stop_hold_pause_state(tmp_path,monkeypatch,state,expected):
    r,now,_,_,_,_,_,_=setup_runtime(tmp_path,monkeypatch)
    r.shortfall_reason='目标已满足，等待下一条离场'
    if state=='stop': r.capture.running=False
    if state=='hold': r.governor.allow_inference=False
    if state=='paused': r.overlay_paused=True
    if state=='unconnected': r.model_ready=False
    status=r._batch_status({'reason':'实测显存14.9，恢复线13GiB'},now[0])
    assert expected in status['shortfall_reason']
    assert r.shortfall_reason==status['shortfall_reason']
