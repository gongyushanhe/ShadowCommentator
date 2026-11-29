"""An anonymous on-screen victory notice is not an identified boss record."""
import asyncio
from dataclasses import replace
import json
import time

import pytest

from shadowcommentator.contracts import CommentResponse, EventType as E, VisionObservation
from shadowcommentator.events import GameEventDetector
from shadowcommentator.memory import MemoryManager
from test_realtime_runtime import image_frame, runtime_combined


def victory(evidence='屏幕出现胜利文字',boss_id=None,confidence=.95):
    return VisionObservation(event_type=E.BOSS_DEFEATED,confidence=confidence,evidence=[evidence],boss_id=boss_id)


def test_anonymous_victory_notice_needs_two_frames_and_latches():
    detector=GameEventDetector()
    first=detector.update(victory(),image_frame(10,1))
    assert first.type==E.BOSS_DEFEATED and not first.confirmed and first.boss_id is None
    second=detector.update(victory(),image_frame(11,2))
    assert second.confirmed and second.boss_id is None and second.first_evidence_at==10
    assert detector.update(victory(),image_frame(12,3)) is None


@pytest.mark.parametrize('evidence',[
    '获得奖励','奖励结算界面','reward screen','画面出现红光','敌人消失',
    '没有胜利文字','未击败字样','尚未出现胜利提示','疑似胜利提示','not defeated message',
    '击败敌人',  # An inferred outcome without explicit on-screen text is insufficient.
])
def test_rewards_negations_and_visual_changes_never_confirm_anonymous_win(evidence):
    detector=GameEventDetector()
    detector.update(victory(evidence),image_frame(10,1))
    assert not detector.update(victory(evidence),image_frame(11,2)).confirmed


@pytest.mark.parametrize('sequence,delta',[(1,1),(2,.1),(2,31)])
def test_same_sequence_or_invalid_crossframe_gap_cannot_confirm_win(sequence,delta):
    detector=GameEventDetector()
    detector.update(victory(),image_frame(10,1))
    assert not detector.update(victory(),image_frame(10+delta,sequence)).confirmed


def test_low_confidence_win_and_wrong_named_boss_still_blocked():
    low=GameEventDetector()
    low.update(victory(confidence=.7),image_frame(10,1))
    assert not low.update(victory(confidence=.7),image_frame(11,2)).confirmed
    named=GameEventDetector()
    named.update(VisionObservation(event_type=E.BOSS_FIGHT,confidence=.95,
                 evidence=['可信旧调用：Boss名和血条'],boss_id='known-boss'),image_frame(10,1))
    named.update(victory(boss_id='wrong-boss'),image_frame(11,2))
    assert not named.update(victory(boss_id='wrong-boss'),image_frame(12,3)).confirmed


def test_production_sanitize_then_detector_confirms_only_anonymous_victory_and_emits(tmp_path):
    async def scenario():
        # A model-supplied boss name remains untrusted even at 99% self confidence.
        observation=victory(boss_id='模型捏造Boss名',confidence=.99)
        runtime,_,emissions=runtime_combined(tmp_path,observation,CommentResponse(text='看到胜利提示了！'))
        runtime.memory=MemoryManager(tmp_path/'temporary-memory.sqlite3')
        runtime.knowledge.format_context=lambda *a,**kw:pytest.fail('匿名胜利不应查询Boss专属资料')
        first_at=time.monotonic()-.6
        try:
            await runtime._analyze(replace(image_frame(first_at,1),simulated=False),0)
            assert not runtime.current_event.confirmed and not runtime.pending_comments
            await runtime._analyze(replace(image_frame(sequence=2),simulated=False),0)
            assert runtime.current_event.confirmed and runtime.current_event.boss_id is None
            assert len(runtime.pending_comments)==1
            comment,trace=next(iter(runtime.pending_comments.values()))
            assert comment.event_type==E.BOSS_DEFEATED
            assert trace['observation']['boss_id']=='模型捏造Boss名'
            assert trace['event_confirmed']
            stored=json.loads(runtime.memory.context(boss_id='模型捏造Boss名'))
            assert not stored['boss_records']
            assert stored['recent_events'][0][0]=='BOSS_DEFEATED'
            assert stored['recent_events'][0][2] is None
            assert any(isinstance(item,dict) and '胜利提示，Boss身份未核实' in item.get('event','') for item in emissions)
        finally:
            runtime.memory.close()
    asyncio.run(scenario())
