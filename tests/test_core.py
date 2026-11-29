import asyncio
from dataclasses import replace
import json
import time
import numpy as np
import pytest
from pydantic import ValidationError
from shadowcommentator.config import AppConfig, ConfigStore
from shadowcommentator.contracts import Comment, EventType as E, Frame, GameEvent, VisionObservation
from shadowcommentator.capture import CaptureManager
from shadowcommentator.events import GameEventDetector
from shadowcommentator.memory import MemoryManager
from shadowcommentator.knowledge import GameKnowledgeBase, KnowledgeEntry
from shadowcommentator.comments import CommentDirector
from shadowcommentator.performance import PerformanceGovernor
from shadowcommentator.vision import LocalVisionEngine


def event(kind=E.EXPLORING, **kwargs):
    return GameEvent(kind,0.95,True,['明确画面证据'],**kwargs)


def frame(seq=1, at=None, simulated=False):
    return Frame(np.zeros((90,160,3),dtype=np.uint8),time.monotonic() if at is None else at,seq,'test',simulated)


@pytest.mark.parametrize('url',['https://example.com','http://192.168.0.1:11434','http://127.0.0.1.example.com','http://user:pass@localhost','http://localhost/remote','http://localhost?foo=1'])
def test_local_only(url):
    with pytest.raises(ValidationError):
        AppConfig(ollama_url=url)


def test_config_roundtrip_unicode_and_corruption(tmp_path):
    store = ConfigStore(tmp_path/'中文路径')
    value = AppConfig(density=0,font_size=48,model='qwen3-vl:2b')
    store.save(value)
    assert store.load() == value
    store.path.write_text('{broken',encoding='utf-8')
    assert store.load() == AppConfig()
    assert store.path.read_text() == '{broken'


def test_critical_crossframe_and_latch_until_recovery():
    d = GameEventDetector()
    o = VisionObservation(event_type=E.PLAYER_DEATH,confidence=.95,evidence=['出现死亡与重试文字'],scene='试验')
    t = time.monotonic()
    assert not d.update(o,frame(1,t)).confirmed
    assert not d.update(o,frame(1,t+.5)).confirmed
    assert d.update(o,frame(2,t+1)).confirmed
    assert d.update(o,frame(3,t+2)) is None
    d.update(VisionObservation(),frame(4,t+3))
    assert d.update(o,frame(5,t+4)) is None
    d.update(VisionObservation(event_type=E.COMBAT,confidence=.95,evidence=['战斗画面']),frame(6,t+5))
    assert not d.update(o,frame(7,t+6)).confirmed
    assert d.update(o,frame(8,t+7)).confirmed


@pytest.mark.parametrize('evidence',['屏幕变暗','敌人消失','没有死亡文字','疑似死亡'])
def test_not_death_from_darkness_or_negation(evidence):
    d = GameEventDetector()
    o = VisionObservation(event_type=E.PLAYER_DEATH,confidence=.99,evidence=[evidence])
    t = time.monotonic()
    d.update(o,frame(1,t))
    assert not d.update(o,frame(2,t+1)).confirmed


def test_victory_requires_previously_seen_named_boss():
    d = GameEventDetector()
    t = time.monotonic()
    victory = VisionObservation(event_type=E.BOSS_DEFEATED,confidence=.95,evidence=['胜利结算文字'],boss_id='test-boss')
    d.update(victory,frame(1,t))
    assert not d.update(victory,frame(2,t+1)).confirmed
    d.update(VisionObservation(event_type=E.BOSS_FIGHT,confidence=.95,evidence=['Boss名与血条可见'],boss_id='test-boss'),frame(3,t+2))
    d.update(victory,frame(4,t+3))
    assert d.update(victory,frame(5,t+4)).confirmed


@pytest.mark.parametrize('kind',[E.PLAYER_DODGE,E.PLAYER_PARRY])
def test_fast_actions_never_faked(kind):
    assert GameEventDetector().update(VisionObservation(event_type=kind,confidence=1,evidence=['一个画面']),frame()).type == E.UNKNOWN


def test_real_memory_gates_and_persistence(tmp_path):
    path = tmp_path/'记忆.sqlite3'
    m = MemoryManager(path)
    assert not m.record_event(event(E.PLAYER_DEATH,simulated=True))
    assert not m.record_event(replace(event(E.PLAYER_DEATH),confirmed=False))
    assert not m.record_event(replace(event(E.PLAYER_DEATH),confidence=.5))
    assert m.record_event(event(E.PLAYER_DEATH))
    assert not m.record_event(event(E.PLAYER_DEATH))
    assert not m.record_comment(Comment('模拟',simulated=True))
    m.close()
    m = MemoryManager(path)
    assert json.loads(m.context())['confirmed_deaths'] == 1
    m.reset()
    assert json.loads(m.context())['confirmed_deaths'] == 0
    m.close()


def test_boss_attempt_not_inflated_by_hit_transitions(tmp_path):
    m = MemoryManager(tmp_path/'memory.sqlite3')
    assert m.record_event(event(E.BOSS_FIGHT,boss_id='test'))
    assert m.record_event(event(E.PLAYER_HIT,boss_id='test'))
    assert not m.record_event(event(E.BOSS_FIGHT,boss_id='test'))
    m.record_event(event(E.PLAYER_DEATH,boss_id='test'))
    assert m.record_event(replace(event(E.BOSS_FIGHT,boss_id='test'),occurred_at=time.monotonic()+1))
    assert json.loads(m.context(boss_id='test'))['boss_records']['BOSS_FIGHT']==2
    m.close()


def entry(id,spoiler=0,boss=None,demo=False):
    return KnowledgeEntry(id=id,title='测试区域',category='boss' if boss else '机制',content='测试区域资料，仅测试不是游戏事实',source='unit-test',confidence=.95,spoiler_level=spoiler,updated_at='2026-11-16',boss_id=boss,demo=demo)


def test_knowledge_filters_spoiler_boss_confidence_and_demo(tmp_path):
    kb = GameKnowledgeBase(tmp_path/'knowledge.json')
    kb.entries = [entry('safe'),entry('spoiler',2),entry('boss',0,'other'),entry('demo',demo=True)]
    e = event(scene='测试区域')
    assert [x.id for x in kb.retrieve(e)] == ['safe']
    assert {x.id for x in kb.retrieve(e,True)} == {'safe','spoiler'}
    assert not kb.retrieve(replace(e,confirmed=False),True)
    assert not kb.retrieve(replace(e,simulated=True),True)


def test_atomic_import_validation_and_plain_text_quarantine(tmp_path):
    kb = GameKnowledgeBase(tmp_path/'knowledge.json')
    doc = tmp_path/'资料.txt'
    doc.write_text('测试区域的重要剧情',encoding='utf-8')
    assert kb.import_file(doc)==1
    assert kb.entries[0].spoiler_level == 3
    assert not kb.retrieve(event(scene='测试区域'),True)  # unverified text requires curation
    bad = tmp_path/'bad.json'
    bad.write_text('[{"id":"bad"}]')
    with pytest.raises(ValidationError):
        kb.import_file(bad)
    assert len(kb.entries)==1


def test_director_density_expiry_cooldown_and_dedup(monkeypatch):
    c = AppConfig(density=100)
    d = CommentDirector(c)
    now=time.monotonic()
    comment=Comment('刚才这一段不错',event_type=E.EXPLORING,created_at=now,expires_at=now+30)
    assert d.accept(comment)
    assert not d.accept(replace(comment,text='换一句'))  # cooldown
    d._last-=30
    assert not d.accept(comment)  # dedup even after cooldown
    assert not d.accept(replace(comment,text='过期',expires_at=now-1))
    d.config=AppConfig(density=0)
    assert not d.accept(replace(comment,text='密度零'))
    d.config=c
    assert not d.accept(replace(comment,text='满轨道'),c.max_comments)


def test_capture_latest_bounded_and_stop_no_new_frames():
    class FakeProvider:
        count=0
        def __init__(self,config): pass
        def grab(self):
            FakeProvider.count+=1
            return np.full((36,64,3),FakeProvider.count*20%255,dtype=np.uint8)
        def close(self): pass
    capture = CaptureManager(AppConfig(),FakeProvider)
    capture.set_fps(10)
    capture.start()
    time.sleep(.36)
    newest=capture.latest()
    assert newest and newest.sequence>=2
    assert capture.dropped>=1
    assert capture.latest() is None
    capture.stop()
    stopped=FakeProvider.count
    time.sleep(.15)
    assert FakeProvider.count==stopped
    assert capture.latest() is None


def test_nvml_hysteresis_and_fps_never_invented():
    class NVML:
        memory=14.1
        utilization=95
        @staticmethod
        def nvmlDeviceGetMemoryInfo(handle):
            return type('M',(),{'used':NVML.memory*1024**3,'total':16*1024**3})()
        @staticmethod
        def nvmlDeviceGetUtilizationRates(handle):
            return type('U',(),{'gpu':NVML.utilization})()
    governor=PerformanceGovernor()
    governor.close()
    governor._nvml=NVML
    governor._handle=object()
    assert not governor.sample()['allow_inference']
    NVML.memory=13.5
    assert not governor.sample()['allow_inference']
    NVML.memory=12.9
    assert governor.sample()['allow_inference']
    assert governor.interval_multiplier>=2
    NVML.utilization=20
    for _ in range(5): governor.sample()
    assert governor.interval_multiplier<2
    assert governor.sample()['game_fps'] is None


def test_invalid_model_json_falls_back_and_generation_does_not_escape(monkeypatch):
    engine=LocalVisionEngine(AppConfig())
    async def invalid(*args): return '{bad JSON'
    monkeypatch.setattr(engine,'_chat',invalid)
    observed=asyncio.run(engine.observe(frame()))
    assert observed.event_type==E.UNKNOWN
    assert asyncio.run(engine.generate(event())).text==''


def test_stale_frame_and_stale_comment_do_not_call_model(monkeypatch):
    engine=LocalVisionEngine(AppConfig())
    async def fail(*args): raise AssertionError('must not infer')
    monkeypatch.setattr(engine,'_chat',fail)
    assert asyncio.run(engine.observe(frame(at=time.monotonic()-100))).event_type==E.UNKNOWN
    assert asyncio.run(engine.generate(replace(event(),occurred_at=time.monotonic()-100))).text==''
