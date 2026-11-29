import time
from types import SimpleNamespace

from shadowcommentator.app.diagnostics import LatencyLedger


def test_display_ack_children_do_not_turn_ten_inferences_into_thirty_samples(tmp_path):
    ledger=LatencyLedger(tmp_path)
    now=time.monotonic()
    for inference in range(10):
        frame=SimpleNamespace(captured_at=now-1,sequence=inference,source='unit-test',simulated=False)
        parent=ledger.begin(frame,1,sample_kind='real_game')
        parent.update(inference_id=parent['trace_id'],t1=now-.9,t2=now-.5,t3=now-.4,
                      expires_at=now+11)
        children=[parent,ledger.fork_candidate(parent,1),ledger.fork_candidate(parent,2)]
        for index,child in enumerate(children):
            ledger.generated(child,f'candidate {index}')
            child.update(t4=now-.3,t5=now-.2)
            assert ledger.finish(child,'unit test ACK',shown_at=now-.1,location={'placement_ok':True})
    summary=ledger.summary('real_game')
    assert summary['counts']['shown']==30
    assert summary['unique_inferences']==summary['visible_inferences']==10
    assert summary['model_latency']['count']==10
    assert summary['latency']['count']==30
    assert not summary['target_pass']
    assert not ledger.pending
