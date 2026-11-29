from types import SimpleNamespace
from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Comment, EventType as E, GameEvent


def test_target_ack_only_one_second_stagger_and_three_per_topic(monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('shadowcommentator.comments.director.time.monotonic',lambda:now[0])
    director=CommentDirector(AppConfig(target_visible=5,density=100),rng=SimpleNamespace(random=lambda:0))
    key=director.evidence_key_for(['火焰可见'])
    event=GameEvent(E.COMBAT,.7,False,['火焰可见'])
    texts=['这火真抢镜','地面还有反光','人物外套挺厚','石路上绕圈了']
    def comment(index):return Comment(texts[index],event_type=E.COMBAT,expires_at=2000,evidence_key=key)
    assert director.decide(comment(0),event=event)['accepted']
    assert not director._shown and not director._evidence_shown and not director._recent
    director.rollback(comment(0))
    assert director.decide(comment(1),event=event)['accepted']
    director.commit(comment(0))
    assert director.decide(comment(1),event=event)['reason']=='冷却中'
    for index in (1,2):
        now[0]+=1.1
        candidate=comment(index)
        assert director.decide(candidate,event=event)['accepted']
        director.commit(candidate)
    now[0]+=1.1
    assert '12秒内3条' in director.decide(comment(3),event=event)['reason']
    now[0]+=12
    assert director.decide(comment(3),event=event)['accepted']


def test_target_cap_expansion_keeps_legacy_and_important_limits():
    import time
    now=time.monotonic()
    event=GameEvent(E.COMBAT,.7,False,['人物可见'])
    comment=Comment('人物衣服还挺厚',event_type=E.COMBAT)
    def director(target):return CommentDirector(AppConfig(target_visible=target,density=100),rng=SimpleNamespace(random=lambda:0))
    target=director(5); target._shown.extend(now-10-i for i in range(5))
    assert target.decide(comment,event=event)['accepted']
    target._shown.extend(now-10-i for i in range(15))
    assert target.decide(comment,event=event)['reason']=='发言频率上限'
    legacy=director(0); legacy._shown.extend(now-10-i for i in range(4))
    assert legacy.decide(comment,event=event)['reason']=='发言频率上限'
    important=director(5); important._important_shown.extend([now-2,now-5])
    death=Comment('这次先歇口气吧',event_type=E.PLAYER_DEATH)
    assert important.decide(death,event=GameEvent(E.PLAYER_DEATH,.95,True,['死亡文字']))['reason']=='重要事件发言上限'
    assert target.cooldown_for(E.COMBAT,cinematic=True)>1
