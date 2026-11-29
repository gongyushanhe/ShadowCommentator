import json
from tools.latency_report import audit


def test_audit_never_turns_analysis_count_into_visible_samples(tmp_path):
    path=tmp_path/'traces.jsonl'
    rows=[{'trace_id':str(i),'sample_kind':'real_game','simulated':False,'displayed':False,
           'generated':True,'reason':'内容重复','model_seconds':1} for i in range(40)]
    path.write_text('\n'.join(json.dumps(x) for x in rows),encoding='utf-8')
    result=audit(path)
    assert result['terminal_attempts']==40 and result['actually_shown']==0
    assert result['metrics']['end_to_end']['p95'] is None
    assert not result['target_pass']


def test_audit_rejects_incomplete_t6_and_simulated_game_label(tmp_path):
    path=tmp_path/'traces.jsonl'
    rows=[{'trace_id':'invalid','sample_kind':'real_game','displayed':True,'t0':0,'t6':1},
          {'trace_id':'fake','sample_kind':'real_game','simulated':True,'displayed':False}]
    path.write_text('\n'.join(json.dumps(x) for x in rows),encoding='utf-8')
    result=audit(path)
    assert len(result['invalid_records'])==2 and result['actually_shown']==0
    assert not result['target_pass']


def test_batch_candidates_do_not_inflate_independent_inference_samples(tmp_path):
    path=tmp_path/'traces.jsonl'
    rows=[]
    for inference in range(10):
        for candidate in range(3):
            rows.append({'trace_id':f'{inference}-{candidate}',
                         'inference_id':str(inference), 'sample_kind':'real_game',
                         'simulated':False,'displayed':True,'generated':True,
                         'reason':'实际显示','location':{'placement_ok':True},
                         **{f't{i}':float(i)/2 for i in range(7)},
                         'expires_at':12., 'model_seconds':1.,
                         'end_to_end_seconds':3.,'evidence_to_visible_seconds':3.})
    path.write_text('\n'.join(json.dumps(x) for x in rows),encoding='utf-8')
    result=audit(path)
    assert not result['invalid_records']
    assert result['actually_shown']==30
    assert result['unique_inferences']==result['visible_inferences']==10
    assert result['metrics']['model']['count']==10
    assert result['metrics']['end_to_end']['count']==30
    assert not result['enough_visible_samples'] and not result['target_pass']
