"""Audit unique terminal traces; never count generated-only rows as E2E successes."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from shadowcommentator.app.diagnostics import distribution


def audit(path, *, sample_kind='real_game'):
    rows, errors, seen = [], [], set()
    for number,line in enumerate(Path(path).read_text(encoding='utf-8').splitlines(),1):
        try:
            row=json.loads(line)
            identity=row['trace_id']
            if identity in seen:
                raise ValueError('重复terminal trace_id')
            seen.add(identity)
            if row.get('sample_kind')!=sample_kind:
                continue
            if sample_kind=='real_game' and row.get('simulated'):
                raise ValueError('真实游戏分组含模拟记录')
            if row.get('displayed'):
                times=[row.get(f't{i}') for i in range(7)]
                if any(not isinstance(x,(int,float)) or not math.isfinite(x) for x in times):
                    raise ValueError('实际显示缺失有效T0-T6')
                if times!=sorted(times):
                    raise ValueError('T0-T6时间倒置')
                if row.get('expires_at') is not None and row['t6']>=row['expires_at']:
                    raise ValueError('过期输出被标为显示')
                location=row.get('location',{})
                if sample_kind=='real_game' and not location.get('placement_ok'):
                    raise ValueError('真实显示未通过位置确认')
            rows.append(row)
        except (ValueError,KeyError,TypeError) as exc:
            errors.append({'line':number,'error':str(exc)})
    shown=[r for r in rows if r.get('displayed')]
    inference_key=lambda row: row.get('inference_id') or row['trace_id']
    inferences={inference_key(r) for r in rows}
    shown_inferences={inference_key(r) for r in shown}
    metrics={}
    for name in ('capture_wait','queue_wait','model','parse','decision','submit','paint','end_to_end','evidence_to_visible'):
        values=[]
        measured=set()
        for r in rows:
            value=r.get(name+'_seconds')
            if value is not None and math.isfinite(value):
                # Shared batch work is one measurement per HTTP inference;
                # submission/paint/end-to-end remain per visible candidate.
                if name in ('capture_wait','queue_wait','model','parse'):
                    key=inference_key(r)
                    if key in measured:
                        continue
                    measured.add(key)
                values.append(value)
        metrics[name]=distribution(values)
    loading=[r for r in shown if r.get('ollama_metrics',{}).get('load_duration',0)/1e9>.1]
    warm=[r for r in shown if r.get('ollama_metrics',{}).get('load_duration',0)/1e9<=.1]
    result={'source':str(path),'sample_kind':sample_kind,'terminal_attempts':len(rows),
            'generated':sum(bool(r.get('generated')) for r in rows),'actually_shown':len(shown),
            'unique_inferences':len(inferences),'visible_inferences':len(shown_inferences),
            'filtered':sum(bool(r.get('generated')) and not r.get('displayed') for r in rows),
            'not_shown_attempts':len(rows)-len(shown),'expired':sum('过期' in r.get('reason','') for r in rows),
            'timeouts':sum('超时' in r.get('reason','') for r in rows),
            'reasons':dict(Counter(r.get('reason','') for r in rows)),'metrics':metrics,
            'loading_e2e':distribution([r['end_to_end_seconds'] for r in loading]),
            'warm_e2e':distribution([r['end_to_end_seconds'] for r in warm]),
            'invalid_records':errors,'enough_visible_samples':len(shown_inferences)>=30,
            'target_pass':not errors and sample_kind=='real_game' and len(shown_inferences)>=30
                          and metrics['end_to_end']['p50']<=5 and metrics['end_to_end']['p95']<=6,
            'notes':['服务端load_duration>0.1秒仅表明本请求有加载开销；不将应用首请求自动称为冷启动。',
                     'T6为应用首次相交绘制确认，不等同物理屏幕扫描；生成未显示不计E2E样本。',
                     '同次推理的候选共享inference_id；30次独立样本按有实际显示的不同推理计数，模型耗时不重复计入。',
                     'queue_wait为取出截图到HTTP开始，包含本地准备；Ollama服务端排队无独立可靠观测。']}
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace',type=Path)
    parser.add_argument('--kind',default='real_game')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    result=audit(args.trace,sample_kind=args.kind)
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(text,encoding='utf-8')
    print(text)
    return 1 if result['invalid_records'] else 0


if __name__=='__main__':
    raise SystemExit(main())
