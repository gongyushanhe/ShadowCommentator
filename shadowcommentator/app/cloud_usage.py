"""Persistent, fail-closed cloud request accounting, without credentials."""
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager
from collections import Counter
import json
import os
from pathlib import Path
import threading
import uuid

_PROCESS_LOCK = threading.RLock()


class CloudUsageError(RuntimeError):
    pass


class CloudUsage:
    def __init__(self, directory):
        self.path = Path(directory) / 'cloud-usage.jsonl'
        self.lock = threading.RLock()

    @contextmanager
    def _locked(self):
        # Lock reservation across independent processes, not only threads.
        with _PROCESS_LOCK, self.lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.with_suffix('.lock').open('a+b') as lockfile:
                    lockfile.seek(0, 2)
                    if lockfile.tell() == 0:
                        lockfile.write(b'0')
                        lockfile.flush()
                    lockfile.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(lockfile.fileno(), msvcrt.LK_LOCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(lockfile.fileno(), fcntl.LOCK_EX)
                    try:
                        yield
                    finally:
                        lockfile.seek(0)
                        if os.name == 'nt':
                            msvcrt.locking(lockfile.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            fcntl.flock(lockfile.fileno(), fcntl.LOCK_UN)
            except OSError as exc:
                raise CloudUsageError('无法锁定云端用量记录，已停止请求') from exc

    def _read(self):
        if not self.path.exists():
            return []
        try:
            rows = [json.loads(line) for line in self.path.read_text(encoding='utf-8').splitlines()]
            for row in rows:
                if row['kind'] not in ('attempt', 'result') or not isinstance(row['id'], str):
                    raise ValueError()
                if datetime.fromisoformat(row['at']).tzinfo is None:
                    raise ValueError()
            return rows
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CloudUsageError('云端用量记录损坏或不可读取，已停止请求') from exc

    def _append(self, row):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':'))+'\n')
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            raise CloudUsageError('无法保存用量记录，已停止请求') from exc

    def reserve(self, config, now=None):
        now = now or datetime.now().astimezone()
        with self._locked():
            rows = self._read()
            attempts = [datetime.fromisoformat(r['at']) for r in rows if r['kind']=='attempt']
            if any(t > now + timedelta(seconds=1) for t in attempts):
                raise CloudUsageError('系统时间早于用量记录，已停止请求')
            if sum(t > now-timedelta(minutes=1) for t in attempts) >= config.cloud_limit_per_minute:
                raise CloudUsageError('已达到每分钟云端请求上限')
            if sum(t > now-timedelta(hours=1) for t in attempts) >= config.cloud_limit_per_hour:
                raise CloudUsageError('已达到每小时云端请求上限')
            if sum(t.astimezone(now.tzinfo).date()==now.date() for t in attempts) >= config.cloud_limit_per_day:
                raise CloudUsageError('已达到每日云端请求上限')
            if config.cloud_stop_on_budget:
                today_ids = {r['id'] for r in rows if r['kind']=='attempt'
                             and datetime.fromisoformat(r['at']).astimezone(now.tzinfo).date()==now.date()}
                results = {r['id']:r for r in rows if r['kind']=='result' and r['id'] in today_ids}
                if not (datetime(2026,11,23,tzinfo=timezone.utc).date() <= now.date() <= datetime(2026,12,23,tzinfo=timezone.utc).date()):
                    raise CloudUsageError('价格资料已过期，预算保护已停止请求')
                if any(i not in results or results[i].get('input_tokens') is None or results[i].get('output_tokens') is None for i in today_ids):
                    raise CloudUsageError('请求用量不完整，预算保护已停止请求')
                amount = sum((results[i]['input_tokens']*2 + results[i]['output_tokens']*8)/1_000_000 for i in today_ids)
                if amount >= config.cloud_daily_budget_cny:
                    raise CloudUsageError('估算费用已达到每日预算警戒值')
            request_id = uuid.uuid4().hex
            self._append({'kind':'attempt','id':request_id,'at':now.isoformat(),'model':'deepseek-flash'})
            return request_id

    def finish(self, request_id, success, usage=None):
        usage = usage if isinstance(usage, dict) else {}
        def valid(value):
            return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        with self._locked():
            self._append({'kind':'result','id':request_id,'at':datetime.now(timezone.utc).isoformat(),
                          'success':bool(success),'input_tokens':valid(usage.get('prompt_tokens')),
                          'output_tokens':valid(usage.get('completion_tokens'))})

    def summary(self):
        with self._locked():
            rows = self._read()
        attempts = [r for r in rows if r['kind']=='attempt']
        results = [r for r in rows if r['kind']=='result']
        matching = bool(attempts) and Counter(r['id'] for r in attempts) == Counter(r['id'] for r in results) and all(n == 1 for n in Counter(r['id'] for r in attempts).values())
        def total(key):
            values = [r.get(key) for r in results]
            return sum(values) if matching and all(isinstance(v,int) and not isinstance(v,bool) and v>=0 for v in values) else None
        inputs, outputs = total('input_tokens'), total('output_tokens')
        current_date = datetime.now().astimezone().date()
        complete = len(attempts)==len(results) and inputs is not None and outputs is not None
        price_current = datetime(2026,11,23).date() <= current_date <= datetime(2026,12,23).date()
        estimate = (inputs*2+outputs*8)/1_000_000 if complete and price_current else None
        return {'requests':len(attempts),'success':sum(r.get('success') is True for r in results),
                'failed':sum(r.get('success') is False for r in results),
                'input_tokens':inputs,'output_tokens':outputs,
                'estimated_cny':estimate,'message':'按2026-11-23高峰价、输入全部缓存未命中估算；实际账单以 DeepSeek 平台为准'}
