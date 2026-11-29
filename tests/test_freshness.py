"""Synthetic pixels and fake inference test freshness, not scene-recognition accuracy."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import cv2
import numpy as np
import pytest

from shadowcommentator.app.freshness import VisualRevisionDetector, describe_source
from shadowcommentator.contracts import Frame
from shadowcommentator.config import AppConfig
from test_batch_runtime import setup_runtime, fresh_snapshot, ack


def pixels(seed):
    return cv2.resize(np.random.default_rng(seed).integers(30,180,(12,16,3),dtype=np.uint8),(640,360),interpolation=cv2.INTER_NEAREST)


def image(seed,at,sequence):
    return Frame(pixels(seed),at,sequence,'synthetic-test',True)


def test_two_stable_distinct_frames_confirm_large_structure_change_once():
    detector=VisualRevisionDetector()
    assert not detector.update(image(1,0,1))['changed']
    assert not detector.update(image(2,.5,2))['changed']
    assert not detector.update(image(2,.8,2))['changed']  # Same sequence is not corroboration.
    result=detector.update(image(2,1,3))
    assert result['changed'] and '像素规则' in result['reason']
    assert not detector.update(image(2,1.5,4))['changed']


def test_one_frame_flash_uniform_brightness_and_local_motion_do_not_change_revision():
    detector=VisualRevisionDetector(); baseline=image(1,0,1)
    detector.update(baseline)
    detector.update(image(2,.5,2))
    assert not detector.update(replace(baseline,captured_at=1,sequence=3))['changed']
    bright=np.minimum(baseline.image.astype(np.int16)+30,255).astype(np.uint8)
    assert not detector.update(Frame(bright,1.5,4,'test'))['changed']
    assert not detector.update(Frame(bright,2,5,'test'))['changed']
    local=baseline.image.copy(); local[:50,:70]=[0,0,240]
    assert not detector.update(Frame(local,3,6,'test'))['changed']
    assert not detector.update(Frame(local,3.5,7,'test'))['changed']


def test_continuous_large_motion_does_not_repeatedly_invalidate_and_cooldown_is_time_based():
    detector=VisualRevisionDetector(); detector.update(image(1,0,1))
    detector.update(image(2,.5,2)); assert detector.update(image(2,1,3))['changed']
    changes=0
    for sequence in range(4,30):
        changes+=detector.update(image(sequence,sequence*.5,sequence))['changed']
    assert changes==0
    other=VisualRevisionDetector(); other.update(image(1,0,1)); other.update(image(2,.5,2)); other.update(image(2,1,3))
    assert not other.update(image(3,2,4))['changed']
    assert not other.update(image(3,2.5,5))['changed']
    assert not other.update(image(3,5.1,6))['changed']
    assert other.update(image(3,5.6,7))['changed']


@pytest.mark.parametrize('delay,accepted',[(7.8,True),(8,False),(9,False),(13,False)])
def test_eight_second_admission_is_checked_before_event_memory(tmp_path,monkeypatch,delay,accepted):
    async def scenario():
        r,now,frame,events,_,calls,_,_=setup_runtime(tmp_path,monkeypatch,delay=delay)
        original=r.vision.analyze_batch
        async def model(*args,**kwargs):
            result=await original(*args,**kwargs)
            fresh_snapshot(r,now[0])
            return result
        r.vision.analyze_batch=model
        await r._analyze(frame,0)
        assert bool(events)==accepted and bool(r.pending_comments)==accepted
        assert len(calls)==1 and calls[0][1]<=2
        if accepted:
            comment,trace=next(iter(r.pending_comments.values()))
            assert comment.expires_at==1008 and comment.scene_revision==0
            assert trace['source_descriptor']==describe_source(frame)
        else:
            assert not r.ledger.pending and not r.candidate_queue
    asyncio.run(scenario())


def test_scene_change_during_http_finishes_naturally_but_rejects_before_memory(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,events,comments,_,_,_=setup_runtime(tmp_path,monkeypatch)
        invalidations=[]; r.signals.scene_invalidated=SimpleNamespace(emit=invalidations.append)
        r._offer_frame(replace(image(1,1000,1),simulated=False))
        original=r.vision.analyze_batch
        entered,release=asyncio.Event(),asyncio.Event()
        async def model(*args,**kwargs):
            entered.set(); await release.wait()
            return await original(*args,**kwargs)
        r.vision.analyze_batch=model
        task=asyncio.create_task(r._analyze(frame,0))
        await entered.wait()
        now[0]=1000.5; r._offer_frame(replace(image(2,now[0],2),simulated=False))
        now[0]=1001; r._offer_frame(replace(image(2,now[0],3),simulated=False))
        assert r.scene_revision==1 and invalidations==[1] and not task.done()
        assert r.scheduler.evidence_at>=1001  # Old trigger evidence was retired.
        release.set(); await task
        assert not events and not comments and not r.pending_comments and not r.candidate_queue
        assert not r.ledger.pending and all('场景已失效' in trace['reason'] for trace in r.ledger.records)
    asyncio.run(scenario())


def test_revision_retires_queue_and_late_ack_without_resetting_ack_budgets(tmp_path,monkeypatch):
    async def scenario():
        r,now,frame,_,comments,_,_,_=setup_runtime(tmp_path,monkeypatch)
        await r._analyze(frame,0); await ack(r,now)
        assert len(r.director._shown)==len(comments)==1 and len(r.candidate_queue)==1
        old_generation=r.generation
        r._advance_scene('test pixel revision')
        assert r.generation==old_generation and r.scene_revision==1
        assert not r.candidate_queue and len(r.director._shown)==1
        assert r.ledger.records[-1]['reason'].startswith('场景已失效')
        # Explicitly exercise the late-ACK revision guard with an old pending item.
        now[0]+=1.1; fresh_snapshot(r,now[0])
        await r._analyze(replace(frame,captured_at=now[0],sequence=4),r.generation)
        comment,trace=next(iter(r.pending_comments.values()))
        await r._command('comment_submitted',{'trace_id':comment.trace_id,'at':now[0]})
        r.scene_revision+=1
        await r._command('comment_visible',{'trace_id':comment.trace_id,'at':now[0]+.05,'location':{}})
        assert len(comments)==1 and len(r.director._shown)==1
        assert trace['reason'].startswith('场景已失效')
    asyncio.run(scenario())


def test_start_and_target_mode_changes_monotonically_reset_revision(tmp_path,monkeypatch):
    async def scenario():
        r,_,_,_,_,_,_,_=setup_runtime(tmp_path,monkeypatch)
        invalidations=[]; r.signals.scene_invalidated=SimpleNamespace(emit=invalidations.append)
        class Capture:
            running=False
            def __init__(self,config): pass
            def start(self): self.running=True
            def stop(self): self.running=False
        monkeypatch.setattr('shadowcommentator.app.runtime.CaptureManager',Capture)
        async def check(): pass
        r._check_model=check
        r.capture_requested.set()
        await r._command('start_capture',{'_capture_epoch':r.capture_epoch})
        assert r.scene_revision==1
        await r._command('settings_changed',AppConfig(density=100,target_visible=0).model_dump())
        await r._command('settings_changed',AppConfig(density=100,target_visible=5).model_dump())
        assert invalidations==[1,2,3] and r.visual_revision_detector.reference is None
    asyncio.run(scenario())


def gray_building(shift=0):
    """Same gray facade/pillars seen from a shifted composition, no color swap."""
    small=np.full((36,64),75,np.uint8)
    for x in (6,24,42):
        cv2.rectangle(small,(x,5),(x+7,32),145,-1)
    cv2.line(small,(0,13),(63,13),40,2)
    cv2.line(small,(0,26),(63,26),45,2)
    shifted=np.roll(small,shift,axis=1)
    return cv2.resize(cv2.cvtColor(shifted,cv2.COLOR_GRAY2BGR),(640,360),interpolation=cv2.INTER_NEAREST)


def facade(shift,at,sequence):
    return Frame(gray_building(shift),at,sequence,'synthetic-gray-building',True)


@pytest.mark.parametrize('cadence',[.5,2.0])
def test_gray_building_composition_change_requires_three_stable_frames(cadence):
    detector=VisualRevisionDetector()
    first=facade(0,0,1); moved=facade(6,cadence,2)
    structure,fraction,color=detector.distance(detector.features(first),detector.features(moved))
    # Exercise the actual normalized-gray CV calculation and specifically the new
    # branch: the unchanged hard-cut thresholds cannot pass this facade movement.
    assert .60<=structure<1.10 and .30<=fraction<.55 and color==0
    detector.update(first)
    assert not detector.update(moved)['changed']
    assert not detector.update(facade(6,cadence*2,3))['changed']
    result=detector.update(facade(6,cadence*3,4))
    assert result['changed'] and '持续停稳的明显构图变化' in result['reason']
    assert not detector.update(facade(6,cadence*4,5))['changed']


def test_gray_composition_candidate_returns_to_reference_or_expires_without_confirming():
    detector=VisualRevisionDetector(); detector.update(facade(0,0,1))
    detector.update(facade(6,2,2))
    assert not detector.update(facade(0,4,3))['changed']
    assert detector.settled_count==0
    detector.update(facade(6,6,4))
    assert not detector.update(facade(6,13,5))['changed']
    assert detector.settled_count==1 and detector.settled_at==13
    assert not detector.update(facade(6,15,6))['changed']
    assert detector.update(facade(6,17,7))['changed']


def test_gray_slow_camera_motion_compares_with_fixed_candidate_not_previous_frame():
    detector=VisualRevisionDetector(); detector.update(facade(0,0,1))
    # Adjacent one-thumbnail-pixel steps look close (.116), but two accumulated
    # steps differ (.233). Comparing only adjacent frames would falsely settle.
    left=detector.features(facade(6,.5,2)); adjacent=detector.features(facade(7,1,3))
    farther=detector.features(facade(8,1.5,4))
    assert detector.distance(left,adjacent)[0]<=.12
    assert detector.distance(left,farther)[0]>.12
    changed=[]
    for index,shift in enumerate(range(6,28),start=2):
        changed.append(detector.update(facade(shift,index*.5,index))['changed'])
    assert not any(changed)


def test_gray_duplicate_frames_flash_brightness_and_hud_do_not_fake_three_frame_stop():
    detector=VisualRevisionDetector(); base=facade(0,0,1); detector.update(base)
    detector.update(facade(6,2,2))
    assert not detector.update(facade(6,4,2))['changed']
    assert detector.settled_count==1
    assert not detector.update(facade(6,6,3))['changed']
    assert detector.settled_count==2
    # Returning to the reference kills a merely two-frame candidate.
    assert not detector.update(facade(0,7,4))['changed']
    bright=np.minimum(base.image.astype(np.int16)+25,255).astype(np.uint8)
    for index in range(5,9):
        assert not detector.update(Frame(bright,index+3,index,'test'))['changed']
    hud=base.image.copy(); hud[:30,:120]=200
    for index in range(9,13):
        assert not detector.update(Frame(hud,index+4,index,'test'))['changed']
