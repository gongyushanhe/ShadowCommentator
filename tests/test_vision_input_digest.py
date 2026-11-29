"""Input diagnostics describe the actual JPEG sent, without persisting pixels."""
import asyncio
import base64
import hashlib
import json
import time

import httpx
import numpy as np

from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Frame
from shadowcommentator.vision import LocalVisionEngine


def test_batch_trace_digest_matches_actual_http_image_and_changes_with_pixels(monkeypatch):
    requests=[]
    actual=httpx.AsyncClient
    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'message':{'content':json.dumps({'e':'unknown','c':.7,'b':'','a':[]})}})
    def client(**kwargs):
        return actual(**kwargs,transport=httpx.MockTransport(respond))
    monkeypatch.setattr('shadowcommentator.vision.engine.httpx.AsyncClient',client)
    engine=LocalVisionEngine(AppConfig())
    digests=[]
    for index,value in enumerate((25,210),1):
        source_at=time.monotonic()
        frame=Frame(np.full((180,320,3),value,dtype=np.uint8),source_at,index,'synthetic-test',True)
        result=asyncio.run(engine.analyze_batch(frame,limit=2))
        assert not result.parse_error
        image=requests[-1]['messages'][-1]['images'][0]
        assert engine.last_preprocess['jpeg_sha256']==hashlib.sha256(base64.b64decode(image)).hexdigest()
        assert engine.last_preprocess['source_captured_at']==source_at
        assert engine.last_preprocess['source_sequence']==index
        digests.append(engine.last_preprocess['jpeg_sha256'])
    assert len(requests)==2 and digests[0]!=digests[1]
