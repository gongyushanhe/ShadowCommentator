import asyncio
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import time

import httpx
import numpy as np
import pytest
from pydantic import ValidationError

from shadowcommentator.config import AppConfig, ConfigStore, DEFAULT_OLLAMA_URL
from shadowcommentator.contracts import EventType, Frame, GameEvent
from shadowcommentator.vision import LocalVisionEngine


@pytest.mark.parametrize('raw,expected', [
    ('http://127.0.0.1:15000', 'http://127.0.0.1:15000'),
    (' http://127.0.0.1:15001/api/ ', 'http://127.0.0.1:15001'),
    ('http://localhost:15000/api', 'http://127.0.0.1:15000'),
    ('http://[::1]:15002/api/', 'http://[::1]:15002'),
    ('http://127.0.0.1:11434/', 'http://127.0.0.1:11434'),
])
def test_url_normalization(raw, expected):
    assert AppConfig(ollama_url=raw).ollama_url == expected


@pytest.mark.parametrize('url', ['http://127.0.0.1:0', 'http://localhost:65536',
                                  'http://localhost:abc', 'http://localhost:',
                                  'http://127.0.0.1:15000/api/api',
                                  'http://127.0.0.1:15000/api/chat',
                                  'http://127.0.0.1:15000/api;bad',
                                  'http://127.0.0.1:15000/?bad=1'])
def test_bad_port_or_api_path_rejected(url):
    with pytest.raises(ValidationError):
        AppConfig(ollama_url=url)


def test_default_port_and_custom_port_persist(tmp_path):
    assert AppConfig().ollama_url == 'http://127.0.0.1:15000'
    store = ConfigStore(tmp_path / '中文配置')
    config = AppConfig(ollama_url='http://localhost:15002/api/', opacity=73, roast=17)
    store.save(config)
    assert store.load() == config
    assert store.load().ollama_url == 'http://127.0.0.1:15002'
    store.save(AppConfig(ollama_url='http://127.0.0.1:11434'))
    assert store.load().ollama_url == 'http://127.0.0.1:11434'  # explicit new choice stays valid


def test_legacy_default_migrates_only_address_without_deleting_data(tmp_path):
    store = ConfigStore(tmp_path)
    raw = AppConfig(opacity=73, speed=131, personality='教练').model_dump()
    raw.pop('ollama_url_version')
    raw['ollama_url'] = 'http://127.0.0.1:11434'
    original = json.dumps(raw, ensure_ascii=False)
    store.path.write_text(original, encoding='utf-8')
    database = tmp_path / 'memory.sqlite3'
    database.write_bytes(b'untouched test sentinel')
    migrated = store.load()
    assert migrated.ollama_url == DEFAULT_OLLAMA_URL
    assert migrated.opacity == 73 and migrated.speed == 131 and migrated.personality == '教练'
    assert store.path.read_text(encoding='utf-8') == original  # reads never delete/rewrite config
    store.save(migrated)
    assert store.load().ollama_url == DEFAULT_OLLAMA_URL
    assert database.read_bytes() == b'untouched test sentinel'
    raw['ollama_url'] = 'http://127.0.0.1:16000'
    store.path.write_text(json.dumps(raw), encoding='utf-8')
    assert store.load().ollama_url == 'http://127.0.0.1:16000'


def test_all_ollama_requests_share_one_origin_and_one_api_path(monkeypatch):
    requests = []
    async def responder(request):
        requests.append(request)
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={'models': [{'name': 'qwen3-vl:2b-instruct'}]})
        data = json.loads(request.content)
        if request.url.path == '/api/generate':
            return httpx.Response(200, json={'done': True})
        if data['messages'][-1].get('images'):
            content = {'event_type':'UNKNOWN', 'confidence':0, 'evidence':[], 'scene':'test', 'boss_id':None, 'summary':'合成图'}
        else:
            content = {'text':'慢慢来，我陪你。', 'style':'encourage'}
        return httpx.Response(200, json={'message': {'content': json.dumps(content, ensure_ascii=False)}})
    client_class = httpx.AsyncClient
    def client(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return client_class(**kwargs, transport=httpx.MockTransport(responder))
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient', client)
    async def case():
        engine = LocalVisionEngine(AppConfig(ollama_url='http://localhost:15000/api/'))
        result = await engine.check()
        assert result['ok'] and result['connected']
        assert '已连接' in result['message'] and ':15000' in result['message']
        await engine.observe(Frame(np.zeros((90,160,3), np.uint8), time.monotonic(), 1, 'synthetic', True))
        comment = await engine.generate(GameEvent(EventType.EXPLORING, .95, True, ['模拟跑图'], simulated=True))
        assert comment.text == '慢慢来，我陪你。'
        await engine.unload()
    asyncio.run(case())
    assert [r.url.path for r in requests] == ['/api/tags', '/api/chat', '/api/chat', '/api/generate']
    assert all(r.url.host == '127.0.0.1' and r.url.port == 15000 for r in requests)


def test_runtime_address_change_cancels_old_request_and_checks_new_service(monkeypatch):
    from test_runtime import make_runtime
    runtime, _, emissions = make_runtime(AppConfig(ollama_url='http://127.0.0.1:11434'))
    engines = []
    class Engine:
        def __init__(self, config):
            self.base_url = config.ollama_url
            engines.append(self)
        async def check(self):
            return {'ok':True, 'message':f'已连接 {self.base_url}', 'models':['qwen3-vl:2b-instruct']}
    monkeypatch.setattr('shadowcommentator.app.runtime.LocalVisionEngine', Engine)
    async def case():
        pending = asyncio.create_task(asyncio.sleep(60))
        runtime.analysis_task = pending
        runtime.model_ready = True
        before = runtime.generation
        runtime.send('settings_changed', AppConfig(ollama_url=DEFAULT_OLLAMA_URL).model_dump())
        assert not runtime.model_ready and runtime.generation > before
        await runtime._command(*runtime.commands.get_nowait())
        assert pending.cancelled() and runtime.analysis_task is None
        assert runtime.model_ready
        assert engines[-1].base_url == DEFAULT_OLLAMA_URL
        assert any('15000' in x.get('model','') for x in emissions)
    asyncio.run(case())


def test_old_service_check_cannot_publish_after_address_change():
    from test_runtime import make_runtime
    runtime, _, emissions = make_runtime()
    async def case():
        began, finish = asyncio.Event(), asyncio.Event()
        async def old_check():
            began.set()
            await finish.wait()
            return {'ok':True, 'message':'旧服务连接结果', 'models':['old']}
        runtime.vision = SimpleNamespace(check=old_check)
        task = asyncio.create_task(runtime._check_model())
        await began.wait()
        runtime.send('settings_changed', AppConfig(ollama_url='http://127.0.0.1:15001').model_dump())
        finish.set()
        await task
        assert not runtime.model_ready
        assert not emissions
    asyncio.run(case())


def test_panel_commits_current_address_before_checking():
    from PySide6.QtWidgets import QApplication
    from shadowcommentator.ui.panel import ControlPanel
    app = QApplication.instance() or QApplication([])
    actions = []
    panel = ControlPanel(lambda a,p: actions.append((a,p)), AppConfig().model_dump())
    try:
        assert panel.controls['ollama_url'].text() == DEFAULT_OLLAMA_URL
        panel.ollama_url_input.setText('http://localhost:15001/api/')
        panel._check_ollama_service()
        assert actions == [('settings_changed', {'ollama_url':'http://127.0.0.1:15001'}), ('check_model', {})]
        panel.ollama_url_input.setText('http://localhost:bad')
        panel._check_ollama_service()
        assert len(actions) == 2
        assert panel.settings['ollama_url'] == 'http://127.0.0.1:15001'
        panel.update_status({'model':'已连接 http://127.0.0.1:15001 · 本地模型已就绪'})
        assert panel.status_labels['model'].text() == '已连接 · 模型就绪'
        assert '15001' in panel.status_labels['model'].toolTip()
    finally:
        panel.hide()
        panel.deleteLater()
        app.processEvents()


def test_unrelated_setting_does_not_invalidate_service_connection():
    from test_runtime import make_runtime
    runtime, _, emissions = make_runtime()
    async def case():
        began, finish = asyncio.Event(), asyncio.Event()
        async def check():
            began.set()
            await finish.wait()
            return {'ok':True, 'message':'已连接', 'models':['qwen3-vl:2b-instruct']}
        runtime.vision = SimpleNamespace(check=check)
        task = asyncio.create_task(runtime._check_model())
        await began.wait()
        runtime.send('settings_changed', AppConfig(font_size=48).model_dump())
        finish.set()
        await task
        assert runtime.model_ready
        assert emissions[-1]['installed_models'] == ['qwen3-vl:2b-instruct']
    asyncio.run(case())
