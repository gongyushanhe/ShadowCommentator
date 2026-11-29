import json

from shadowcommentator.config import AppConfig,ConfigStore


def test_target_and_focus_survive_restart_without_migrating_other_preferences(tmp_path):
    store=ConfigStore(tmp_path)
    config=AppConfig(target_visible=5,vision_focus='action',density=98,speed=105,
                     font_size=37,remote_streaming=True,ollama_url='http://127.0.0.1:15000/api')
    store.save(config)
    restored=ConfigStore(tmp_path).load()
    assert restored==config
    assert json.loads(store.path.read_text(encoding='utf-8'))['target_visible']==5
    restored.target_visible=0
    store.save(restored)
    assert store.load().target_visible==0
    assert store.load().ollama_url=='http://127.0.0.1:15000'


def test_existing_settings_keep_legacy_pacing_and_all_user_preferences(tmp_path):
    store=ConfigStore(tmp_path)
    prior={'density':98,'font_size':37,'speed':105,'remote_streaming':True,
           'ollama_url':'http://127.0.0.1:15000','ollama_url_version':1}
    store.path.write_text(json.dumps(prior),encoding='utf-8')
    original=store.path.read_bytes()
    loaded=store.load()
    assert loaded.target_visible==0 and loaded.vision_focus=='full'
    assert loaded.density==98 and loaded.speed==105 and loaded.remote_streaming
    assert store.path.read_bytes()==original
