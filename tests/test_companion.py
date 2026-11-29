"""Companion floor is offline and independent of model confidence or GPU readiness."""
from dataclasses import replace
import random
from types import SimpleNamespace

import pytest

from shadowcommentator.comments.companion import CompanionFloor
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType


def snapshot(now=1000,*,ai=0,companion=0,pending_ai=0,pending_companion=0,active=None,capacity=12,coverage=0):
    return {'measured_at':now,'visible_by_origin':{'ai':ai,'companion':companion,'manual':0,'simulation':0},
        'pending_by_origin':{'ai':pending_ai,'companion':pending_companion,'manual':0,'simulation':0},
        'active':ai+companion+pending_ai+pending_companion if active is None else active,
        'capacity':capacity,'coverage_seconds':coverage,'window_visible':True}


def offer(floor,config=None,state=None,now=1000,**flags):
    return floor.offer(config or AppConfig(),snapshot(now) if state is None else state,
        observing=flags.get('observing',True),paused=flags.get('paused',False),now=now)


def test_model_unknown_low_confidence_and_gpu_hold_do_not_prevent_local_companion():
    config=SimpleNamespace(**AppConfig(target_visible=0).model_dump(),model_ready=False,gpu_allow_inference=False,confidence=0)
    floor=CompanionFloor(random.Random(1))
    comment=offer(floor,config)
    assert comment and comment.text.startswith('【陪聊】')
    assert comment.origin=='companion' and comment.scene_revision is None
    assert comment.event_type==EventType.UNKNOWN and not comment.simulated
    assert comment.trace_id.startswith('companion-') and comment.expires_at-comment.created_at==5
    assert floor.shown_count==0


def test_rapid_poll_only_one_pending_and_ack_is_idempotent():
    floor=CompanionFloor(random.Random(1))
    comment=offer(floor)
    for _ in range(30): assert offer(floor) is None
    assert floor.pending is comment and floor.shown_count==0
    assert floor.visible(comment.trace_id,1000.1)
    assert not floor.visible(comment.trace_id,1000.2)
    assert floor.shown_count==1 and floor.pending is None
    assert offer(floor,state=snapshot(1000),now=1000.3) is None  # ACK predates this stale-occupancy snapshot.
    newer=offer(floor,state=snapshot(1000.4),now=1000.4)
    assert newer and newer.text!=comment.text
    assert not floor.visible(comment.trace_id,1000.5) and floor.pending is newer


def test_failure_and_timeout_backoff_do_not_consume_deck_or_display_count():
    floor=CompanionFloor(random.Random(1))
    first=offer(floor)
    floor.failed(first.trace_id,1000.1)
    assert floor.shown_count==0 and not floor._recent and not floor._seen
    assert offer(floor,now=1001.09) is None
    second=offer(floor,now=1001.11)
    assert second.text==first.text and second.trace_id!=first.trace_id
    assert not floor.visible(second.trace_id,second.expires_at)
    assert floor.shown_count==0
    assert offer(floor,now=second.expires_at+.99) is None
    assert offer(floor,now=second.expires_at+1.01).text==first.text


def test_offer_expires_unacknowledged_pending_with_backoff():
    floor=CompanionFloor()
    first=offer(floor)
    assert offer(floor,now=first.expires_at) is None and floor.pending is None
    assert offer(floor,now=first.expires_at+.5) is None
    assert offer(floor,now=first.expires_at+1.1)
    assert floor.shown_count==0


def test_coverage_relay_uses_last_exit_not_first_ai_exit():
    floor=CompanionFloor()
    state=snapshot(ai=2,coverage=8)
    state['ai_next_exit_seconds']=.1
    assert offer(floor,state=state) is None
    state['coverage_seconds']=2
    assert offer(floor,state=state)


@pytest.mark.parametrize('state',[
    snapshot(pending_ai=1),snapshot(pending_companion=1),snapshot(active=12,capacity=12),
    snapshot(now=998.9),snapshot(now=1000.1),snapshot(ai=1,coverage=3),snapshot(ai=1,coverage=None),
])
def test_pending_capacity_or_invalid_coverage_snapshot_waits(state):
    floor=CompanionFloor()
    assert offer(floor,state=state) is None and floor.shown_count==0


def test_manual_and_simulation_only_do_not_count_as_automatic_coverage_but_use_capacity():
    state=snapshot(active=5)
    state['visible_by_origin'].update(manual=3,simulation=2)
    state['coverage_seconds']=30
    floor=CompanionFloor()
    assert offer(floor,state=state)
    floor.cancel(); state['active']=12
    assert offer(floor,state=state) is None


@pytest.mark.parametrize('change,observing,paused',[
    ({'companion_enabled':False},True,False),({'enabled':False},True,False),
    ({'density':0},True,False),({'benchmark_mode':'overlay'},True,False),
    ({},False,False),({},True,True),
])
def test_eligibility_gates_do_not_emit(change,observing,paused):
    config=AppConfig(**change)
    floor=CompanionFloor()
    assert not floor.eligible(config,observing=observing,paused=paused)
    assert offer(floor,config,observing=observing,paused=paused) is None
    assert floor.pending is None and floor.shown_count==0


def test_cancel_keeps_shown_total_and_can_immediately_resume_after_failure():
    floor=CompanionFloor()
    first=offer(floor); assert floor.visible(first.trace_id,1000.1)
    second=offer(floor,now=1000.3); floor.failed(second.trace_id,1000.4)
    assert offer(floor,now=1000.5) is None
    floor.cancel()
    assert offer(floor,now=1000.5) and floor.shown_count==1


def test_window_hidden_cannot_offer_and_cancels_unpainted_pending():
    floor=CompanionFloor()
    comment=offer(floor)
    hidden=snapshot(); hidden['window_visible']=False
    assert offer(floor,state=hidden) is None and floor.pending is None
    assert '不可见' in floor.reason and not floor.visible(comment.trace_id,1000.1)
    state=snapshot(1000.2); state.pop('window_visible')
    assert offer(floor,state=state,now=1000.2)  # Older snapshot adapters remain compatible.


@pytest.mark.parametrize('personality,minimum',[('损友',36),('温柔',16),('教练',16),('战术教练',16)])
def test_local_decks_rotate_after_acks_without_specific_combat_claims(personality,minimum):
    floor=CompanionFloor(random.Random(42))
    config=AppConfig(personality=personality,roast=45)
    text=[]
    forbidden=('刚闪避','又死','这个Boss','这个boss','残血','胜利','击败','受伤','格挡成功')
    for index in range(minimum):
        now=1000+index
        comment=offer(floor,config,now=now)
        assert comment is not None
        assert not any(word in comment.text for word in forbidden)
        text.append(comment.text)
        assert floor.visible(comment.trace_id,now+.1)
    assert len(set(text))==minimum and floor.shown_count==minimum
    assert offer(floor,config,now=1000+minimum).text!=text[-1]


def test_roast_changes_local_deck_direction_without_external_data():
    soft=CompanionFloor._deck(AppConfig(roast=0))
    spicy=CompanionFloor._deck(AppConfig(roast=100))
    assert soft[0]!=spicy[0] and set(soft[1])!=set(spicy[1])


def test_many_user_roast_switches_never_stall_or_repeat_recent_ack_even_after_failure():
    # Seed 0 reproduced a public-API stall at the 54th offer before the fix:
    # moderate -> mild -> moderate, with shared phrases ACKed from the mild pool.
    floor=CompanionFloor(random.Random(0))
    config=AppConfig(personality='损友',roast=45)
    history=[]
    clock=1000.0
    phases=[(45,20),(20,24),(45,20),(85,40),(45,40),(20,30)]
    for roast,length in phases:
        config.roast=roast  # Actual user preference changes, no internal-set edits.
        for _ in range(length):
            comment=offer(floor,config,now=clock)
            assert comment is not None, (roast,len(history),floor.reason)
            assert comment.text not in history[-24:]
            if len(history) in (0,53,91):
                total=floor.shown_count
                floor.failed(comment.trace_id,clock+.05)
                assert floor.shown_count==total
                assert offer(floor,config,now=clock+.5) is None
                clock+=1.1
                retry=offer(floor,config,now=clock)
                assert retry is not None and retry.text==comment.text
                comment=retry
            assert floor.visible(comment.trace_id,clock+.1)
            history.append(comment.text)
            clock+=1
    assert len(history)==sum(length for _,length in phases)==floor.shown_count
