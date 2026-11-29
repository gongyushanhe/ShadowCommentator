"""Bounded per-attempt latency ledger. Only first visible-paint ACKs are successes."""
from collections import Counter, deque
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import time
import uuid


def distribution(values):
    values = sorted(values)
    if not values:
        return {'count':0,'p50':None,'p95':None,'average':None,'maximum':None}
    return {'count':len(values),'p50':values[math.ceil(.5*len(values))-1],
            'p95':values[math.ceil(.95*len(values))-1],
            'average':sum(values)/len(values),'maximum':values[-1]}


class LatencyLedger:
    def __init__(self, directory: Path):
        self.path = Path(directory)/'latency-v4.jsonl'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.pending = {}
        self.records = deque(maxlen=2000)
        self.counts = Counter()
        self.reasons = Counter()
        self._lock = threading.RLock()

    def begin(self, frame, generation, *, evidence_at=None, sample_kind='unverified', window=0):
        trace = {'trace_id':uuid.uuid4().hex, 'utc':datetime.now(timezone.utc).isoformat(),
                 't0':frame.captured_at,'evidence_at':evidence_at or frame.captured_at,
                 'dequeued_at':time.monotonic(), 'frame_sequence':frame.sequence,
                 'source':frame.source,'simulated':frame.simulated, 'sample_kind':sample_kind,
                 'window':window,'generation':generation,'generated':False,
                 **{f't{i}':None for i in range(1,7)}}
        with self._lock:
            self.pending[trace['trace_id']] = trace
            self.counts['attempted'] += 1
        return trace

    def generated(self, trace, text):
        with self._lock:
            if not trace['generated'] and text.strip():
                trace['generated'] = True
                trace['text'] = text
                self.counts['generated'] += 1

    def fork_candidate(self, parent, index):
        """One inference can have independent candidate display outcomes."""
        trace = dict(parent)
        trace.update(trace_id=uuid.uuid4().hex, candidate_index=index, generated=False,
                     t4=None, t5=None, t6=None)
        trace.pop('text', None)
        with self._lock:
            self.pending[trace['trace_id']] = trace
            self.counts['attempted'] += 1
        return trace

    def finish(self, trace, reason, *, shown_at=None, location=None):
        with self._lock:
            if self.pending.pop(trace['trace_id'], None) is None:
                return False
            trace['location'] = location or {}
            valid_ack = (shown_at is not None and trace.get('t5') is not None
                         and shown_at >= trace['t5'] >= trace['t0']
                         and (trace.get('t4') is None or trace['t5'] >= trace['t4'])
                         and (trace.get('expires_at') is None or shown_at < trace['expires_at']))
            if shown_at is not None and not valid_ack:
                reason = '覆盖层提交失败（无有效入层时间或回执过期）'
            trace['reason'] = reason
            if valid_ack:
                trace['t6'] = shown_at
                trace['displayed'] = True
                self.counts['shown'] += 1
            else:
                trace['displayed'] = False
                self.counts['not_shown_attempts'] += 1
                if trace['generated']:
                    self.counts['filtered'] += 1
            if '过期' in reason:
                self.counts['expired'] += 1
            if '超时' in reason:
                self.counts['timeouts'] += 1
            self.reasons[reason] += 1
            for name, start, end in [('capture_wait','t0','dequeued_at'),('queue_wait','dequeued_at','t1'),
                                     ('model','t1','t2'),('parse','t2','t3'),('decision','t3','t4'),
                                     ('submit','t4','t5'),('paint','t5','t6'),('end_to_end','t0','t6'),
                                     ('evidence_to_visible','evidence_at','t6'),
                                     ('semantic_evidence_to_visible','semantic_evidence_at','t6')]:
                a,b = trace.get(start),trace.get(end)
                trace[name+'_seconds'] = max(0,b-a) if a is not None and b is not None else None
            trace['comment_generation_seconds'] = None  # Combined inference cannot split this honestly.
            snapshot = dict(trace)
            self.records.append(snapshot)
            if self.path.exists() and self.path.stat().st_size > 5_000_000:
                self.path.replace(self.path.with_suffix('.jsonl.1'))
            with self.path.open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(snapshot,ensure_ascii=False)+'\n')
            return True

    def summary(self, sample_kind=None):
        with self._lock:
            records = [r for r in self.records if sample_kind is None or r['sample_kind']==sample_kind]
            visible = [r for r in records if r.get('displayed')]
            durations = [r['end_to_end_seconds'] for r in visible]
            model_by_inference = {}
            for record in records:
                if record.get('model_seconds') is not None:
                    model_by_inference.setdefault(record.get('inference_id',record['trace_id']),record['model_seconds'])
            model = list(model_by_inference.values())
            visible_inferences = {r.get('inference_id',r['trace_id']) for r in visible}
            now = time.monotonic()
            return {'latency':distribution(durations),'evidence_latency':distribution([r['evidence_to_visible_seconds'] for r in visible]),
                    'model_latency':distribution(model),'counts':dict(self.counts) if sample_kind is None else dict(Counter({'attempted':len(records),'generated':sum(r['generated'] for r in records),'shown':len(visible),'filtered':sum(r['generated'] and not r['displayed'] for r in records),'not_shown_attempts':len(records)-len(visible),'expired':sum('过期' in r['reason'] for r in records)})),
                    'pending':len(self.pending),'comments_per_minute':sum(r['t6']>=now-60 for r in visible),
                    'unique_inferences':len(model_by_inference),'visible_inferences':len(visible_inferences),
                    'reasons':dict(self.reasons), 'measurement':'first intersecting application paint; not physical scanout',
                    'target_pass':sample_kind=='real_game' and len(visible_inferences)>=30
                        and distribution(durations)['p50']<=5 and distribution(durations)['p95']<=6}

