from shadowcommentator.comments import CommentDirector
from shadowcommentator.config import AppConfig,ConfigStore
from shadowcommentator.contracts import Comment
from test_batch_runtime import setup_runtime


def test_companion_cannot_consume_ai_decision_or_ack_budget():
    director=CommentDirector(AppConfig(density=100,target_visible=5))
    comment=Comment('【陪聊】我的武功：嘴硬',origin='companion')
    assert not director.decide(comment)['accepted']
    assert not director.commit(comment)
    assert not director.accept(comment)
    assert not director._shown and not director._recent and not director._evidence_shown


def test_ai_target_excludes_other_sources_but_all_sources_use_capacity(tmp_path,monkeypatch):
    runtime,now,*_=setup_runtime(tmp_path,monkeypatch)
    runtime.overlay_snapshot.update(active=6,visible=6,
        active_by_origin={'ai':1,'companion':1,'manual':3,'simulation':1},
        visible_by_origin={'ai':1,'companion':1,'manual':3,'simulation':1})
    assert runtime._batch_demand(now[0])==2
    assert runtime._batch_status({},now[0])['visible_now']==1
    runtime.overlay_snapshot.update(active=12,
        active_by_origin={'ai':1,'companion':1,'manual':9,'simulation':1})
    assert runtime._batch_demand(now[0])==0


def test_companion_preference_persists_independently_of_ai_density(tmp_path):
    store=ConfigStore(tmp_path)
    current=AppConfig(density=98,font_size=39,target_visible=5)
    assert current.companion_enabled
    current.companion_enabled=False
    store.save(current)
    restored=store.load()
    assert not restored.companion_enabled and restored.density==98
    assert restored.font_size==39 and restored.target_visible==5
