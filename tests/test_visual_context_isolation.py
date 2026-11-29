"""Regression tests for model-prose feedback and ACK-scoped evidence topics.

All observations are test doubles. No model, game screenshot or user database is used.
"""
import asyncio
from dataclasses import replace
import json
import time
from types import SimpleNamespace

import pytest

from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Comment, CommentResponse, EventType as E, GameEvent, VisionObservation
from shadowcommentator.memory import MemoryManager
from shadowcommentator.vision import LocalVisionEngine
from test_realtime_runtime import image_frame, runtime_combined


POISON = '鬼草阿花红色植物覆盖'


def real_frame(sequence=1):
    return replace(image_frame(sequence=sequence),simulated=False)


def polluted_memory(count=7):
    return json.dumps({'confirmed_deaths':count,'scene':POISON,'summary':POISON,
        'recent_comments':[POISON],'recent_events':[[POISON]],'boss_records':{POISON:99}},ensure_ascii=False)


@pytest.mark.parametrize('count',[7,None,True,-1,'7'])
def test_combined_context_excludes_all_old_model_text_and_only_allows_integer_scalar(tmp_path,count):
    async def scenario():
        observation=VisionObservation(event_type=E.COMBAT,confidence=.9,evidence=['人物站在火堆旁'],
            summary=POISON,scene=POISON,boss_id=POISON)
        runtime,records,_=runtime_combined(tmp_path,observation,CommentResponse(text='这火光有点晃眼。'))
        runtime.current_event=GameEvent(E.BOSS_FIGHT,.99,True,[POISON],POISON,POISON)
        runtime.short_memory.append(POISON)
        runtime.recent_comments.append(POISON)
        runtime.memory.context=lambda *args:polluted_memory(count)
        runtime.knowledge.format_context=lambda *args,**kwargs:pytest.fail('旧模型身份不得用于本轮KB查询')
        runtime.personality.prompt=lambda *args:pytest.fail('旧事件派生人格文本不得进入当前视觉')
        contexts=[]
        original=runtime.vision.analyze
        async def analyze(frame,context=''):
            contexts.append(context)
            return await original(frame,context)
        runtime.vision.analyze=analyze
        await runtime._analyze(real_frame(),0)
        await runtime._analyze(real_frame(2),0)
        assert len(contexts)==2
        for context in contexts:
            assert POISON not in context
            data=json.loads(context)
            assert data['preferences']['personality']==runtime.config.personality
            if type(count) is int and count>=0:
                assert data['history_counts']=={'confirmed_deaths':count}
            else:
                assert 'history_counts' not in data
            assert 'scene' not in data and 'boss_records' not in data
        assert all(event.boss_id is None for event in records if isinstance(event,GameEvent))
    asyncio.run(scenario())


@pytest.mark.parametrize('boss_id',['鬼草','UNKNOWN','任意模型自报名'])
def test_unverified_boss_identity_is_diagnostic_only_not_current_event_or_sqlite(tmp_path,boss_id):
    async def scenario():
        observation=VisionObservation(event_type=E.BOSS_FIGHT,confidence=.99,
            evidence=['人物与敌人生命条可见'],boss_id=boss_id)
        runtime,_,_=runtime_combined(tmp_path,observation,CommentResponse(text='这边看着有点紧张。'))
        runtime.memory=MemoryManager(tmp_path/'temporary-history.sqlite3')
        try:
            await runtime._analyze(real_frame(),0)
            assert runtime.current_event.boss_id is None
            comment,trace=next(iter(runtime.pending_comments.values()))
            assert trace['observation']['boss_id']==boss_id
            assert comment.evidence_key==CommentDirector.evidence_key_for(observation.evidence)
            saved=json.loads(runtime.memory.context())
            assert not saved['boss_records']
            assert boss_id not in json.dumps(saved,ensure_ascii=False)
        finally:
            runtime.memory.close()
    asyncio.run(scenario())


def test_uncertain_observation_is_not_added_to_short_memory_and_ui_score_is_labeled(tmp_path):
    async def scenario():
        observation=VisionObservation(event_type=E.UNKNOWN,confidence=.65,evidence=['人物站在庭院'],summary=POISON)
        runtime,_,emissions=runtime_combined(tmp_path,observation,CommentResponse(text='院子里还挺安静。'))
        await runtime._analyze(real_frame(),0)
        assert not runtime.short_memory
        messages=[item['event'] for item in emissions if isinstance(item,dict) and 'event' in item]
        assert any('未识别明确事件' in text and '模型自报置信度' in text for text in messages)
    asyncio.run(scenario())


def test_prompt_prioritizes_current_people_enemies_health_and_ui_without_second_call(tmp_path):
    async def scenario():
        runtime,_,_=runtime_combined(tmp_path,VisionObservation(),CommentResponse())
        runtime.memory.context=lambda *args:polluted_memory()
        runtime.short_memory.append(POISON)
        runtime.recent_comments.append(POISON)
        engine=LocalVisionEngine(runtime.config)
        calls=[]
        async def chat(messages,schema):
            calls.append(messages)
            return json.dumps({'e':'unknown','c':.6,'f':'人物与火光','t':'这火还挺亮','s':'normal','b':''},ensure_ascii=False)
        engine._chat=chat
        runtime.vision=engine
        await runtime._analyze(real_frame(),0)
        assert len(calls)==1
        system=calls[0][0]['content']
        assert all(word in system for word in ('当前帧人物','敌人','生命条','交互UI','不能仅凭红色','模型自报置信度不是独立事实'))
        assert POISON not in calls[0][-1]['content']
        assert engine.config.max_tokens==128 and runtime.config.comment_ttl==12
    asyncio.run(scenario())


def test_evidence_key_normalizes_fact_order_case_and_punctuation_without_labels():
    assert Comment('legacy positional compatible').evidence_key==''
    assert CommentDirector.evidence_key_for([' RED FLAME！','人物可见'])==CommentDirector.evidence_key_for(['人物可见。','red flame'])
    assert CommentDirector.evidence_key_for([' ','...'])==''


def director():
    return CommentDirector(AppConfig(density=100),rng=SimpleNamespace(random=lambda:0))


def test_same_facts_cross_event_labels_are_blocked_only_after_ack_and_expire_after_120s(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.comments.director.time.monotonic',lambda:now[0])
    d=director()
    facts=['人物与火堆可见']
    key=d.evidence_key_for(facts)
    first=Comment('这段路看着真危险',event_type=E.COMBAT,expires_at=2000,evidence_key=key)
    next_comment=Comment('火光倒映在地面上',event_type=E.UNKNOWN,expires_at=2000,evidence_key=key)
    event=GameEvent(E.COMBAT,.7,False,facts)
    uncertain=GameEvent(E.UNKNOWN,.7,False,facts)
    assert d.decide(first,event=event)['accepted']
    assert not d._evidence_shown  # An unpainted/pending comment consumes no topic.
    d.rollback(first)  # A failed submission also consumes no topic.
    assert d.decide(next_comment,event=uncertain,allow_unknown=True,grounded=True)['accepted']
    d.commit(first)
    now[0]+=50
    refused=d.decide(next_comment,event=uncertain,allow_unknown=True,grounded=True)
    assert not refused['accepted'] and '主题重复' in refused['reason']
    now[0]+=71
    assert d.decide(next_comment,event=uncertain,allow_unknown=True,grounded=True)['accepted']


def test_distinct_confirmed_important_event_uses_own_gate_instead_of_topic_lock(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.comments.director.time.monotonic',lambda:now[0])
    d=director()
    key=d.evidence_key_for(['死亡重试文字'])
    old=Comment('这处画面有些特别',event_type=E.EXPLORING,evidence_key=key)
    d.commit(old)
    now[0]+=3
    death=Comment('先缓口气再继续吧',event_type=E.PLAYER_DEATH,evidence_key=key)
    confirmed=GameEvent(E.PLAYER_DEATH,.95,True,['死亡重试文字'])
    assert d.decide(death,event=confirmed)['accepted']
    assert not d.decide(death,event=replace(confirmed,confirmed=False))['accepted']
