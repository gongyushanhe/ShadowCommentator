"""Offline in-memory resolution comparison using an explicitly selected real HWND.

No images are written and no sample is eligible for production end-to-end latency
statistics. Keep the selected game running. Calls are strictly serial.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from shadowcommentator.capture import FrameUnavailable, WGCCaptureProvider, enumerate_windows
from shadowcommentator.config import ConfigStore
from shadowcommentator.contracts import Frame
from shadowcommentator.performance import PerformanceGovernor
from shadowcommentator.vision import LocalVisionEngine


def write_report(path: Path, report: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def fresh_frame(config, group: int) -> tuple[Frame, dict]:
    provider = WGCCaptureProvider(config)
    provider.set_fps(2)
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline:
            try:
                image = provider.grab()
                captured_at = provider.captured_at
                if captured_at is None or time.monotonic()-captured_at > 1:
                    continue
                return Frame(image, captured_at, group, provider.name, False), dict(provider.diagnostics)
            except FrameUnavailable:
                continue
        raise TimeoutError('未在10秒内取得1秒以内的新鲜游戏帧')
    finally:
        provider.close()


def check_gpu(governor, report):
    stats = governor.sample()
    report['last_gpu_status'] = stats
    if stats.get('vram_used_gb') is None or stats.get('gpu_utilization') is None:
        raise RuntimeError('无法取得可靠NVML数据，终止游戏优先的性能比较')
    if not stats['allow_inference'] or stats.get('gpu_protection'):
        raise RuntimeError('显存或持续GPU高负载保护生效，终止新增模型请求')
    return stats


async def run(args, report):
    saved = ConfigStore(PROJECT_ROOT/'data').load()
    if saved.ollama_url != 'http://127.0.0.1:15000' or saved.model != 'qwen3-vl:2b-instruct':
        raise RuntimeError('现配置地址或模型与授权15000/2b-instruct不一致；不会擅自切换')
    windows = {window.hwnd: window for window in enumerate_windows()}
    if args.hwnd not in windows:
        raise RuntimeError('明确指定的目标HWND不存在或不可捕获；不会猜测其它窗口')
    window = windows[args.hwnd]
    report['target'] = {'hwnd': args.hwnd, 'title': window.title, 'rect': window.rect}
    # Private probe-only overrides. Do not save and do not rewrite a Frame's T0.
    config = saved.model_copy(update={'target_hwnd': args.hwnd, 'capture_backend':'wgc',
                                      'input_width':1024, 'input_height':1024, 'frame_max_age':60.0})
    report['configuration'] = {'url':config.ollama_url, 'model':config.model,
        'context_length':config.context_length,'max_tokens':config.max_tokens,
        'keep_alive':config.model_keep_alive,'probe_only_frame_max_age_seconds':60,
        'configuration_saved':False,'production_frame_max_age_unchanged':saved.frame_max_age}
    governor = PerformanceGovernor(config)
    try:
        check_gpu(governor,report)
        engine = LocalVisionEngine(config)
        status = await engine.check()
        report['connection'] = status
        if not status['ok']:
            raise RuntimeError(status['message'])
        group = 1
        current_frame, diagnostics = fresh_frame(config,group)
        report['capture_groups'].append({'group':group,'captured_at_monotonic':current_frame.captured_at,
            'shape':list(current_frame.image.shape),'diagnostics':diagnostics})
        cases = [('warmup',896,0)] + [('comparison',edge,repeat+1) for repeat in range(args.repeats) for edge in (768,896,1024)]
        for phase,edge,repeat in cases:
            before = check_gpu(governor,report)
            if time.monotonic()-current_frame.captured_at > 60:
                group += 1
                current_frame, diagnostics = fresh_frame(config,group)
                report['capture_groups'].append({'group':group,'captured_at_monotonic':current_frame.captured_at,
                    'shape':list(current_frame.image.shape),'diagnostics':diagnostics,
                    'refresh_reason':'前一帧超过60秒；不同group不是同一画面，不能直接比较识别质量'})
            engine.config = config.model_copy(update={'vision_long_edge':edge})
            start = time.monotonic()
            row = {'phase':phase,'long_edge':edge,'repeat':repeat,'capture_group':group,
                   'frame_captured_at_monotonic':current_frame.captured_at,'frame_age_at_request_seconds':start-current_frame.captured_at,
                   'gpu_before':before,'eligible_for_production_latency':False}
            try:
                result = await engine.analyze(current_frame,context='本次为真实游戏截图分辨率比较。只根据当前画面事实输出，不编造角色名、剧情和胜负。')
                row.update({'schema_valid':not bool(result.parse_error),'parse_error':result.parse_error,
                    'confidence':result.observation.confidence,'event_type':result.observation.event_type.value,
                    'scene':result.observation.scene,'visible_facts':result.observation.evidence,
                    'comment':result.comment.model_dump(),'preprocess_seconds':result.preprocess_seconds,
                    'model_http_seconds':result.t2-result.t1,'json_parse_seconds':result.t3-result.t2,
                    't1':result.t1,'t2':result.t2,'t3':result.t3,
                    'server_metrics_nanoseconds':dict(engine.last_ollama_metrics),
                    'server_load_seconds':(engine.last_ollama_metrics.get('load_duration') or 0)/1e9,
                    'server_done_reason':engine.last_done_reason})
            except Exception as exc:
                row.update({'schema_valid':False,'error':f'{type(exc).__name__}: {exc}'})
            row['frame_age_at_finish_seconds'] = time.monotonic()-current_frame.captured_at
            row['wall_seconds'] = time.monotonic()-start
            report['samples'].append(row)
            write_report(args.output,report)
            print(json.dumps({'phase':phase,'edge':edge,'schema_valid':row.get('schema_valid'),
                'model_seconds':row.get('model_http_seconds'),'confidence':row.get('confidence'),
                'frame_age':row['frame_age_at_finish_seconds']},ensure_ascii=False),flush=True)
            # Sample after every completed request as well as before the next one.
            check_gpu(governor,report)
        report['comparison_same_frame'] = len({row['capture_group'] for row in report['samples'] if row['phase']=='comparison'})==1
        report['summary'] = {str(edge):{
            'requests':len(rows), 'schema_valid_count':sum(row.get('schema_valid',False) for row in rows),
            'mean_model_http_seconds':statistics.mean([row['model_http_seconds'] for row in rows if 'model_http_seconds' in row]) if any('model_http_seconds' in row for row in rows) else None,
            'confidence_values':[row.get('confidence') for row in rows],
            'scene_values':[row.get('scene') for row in rows]}
            for edge in (768,896,1024)
            for rows in [[row for row in report['samples'] if row['phase']=='comparison' and row['long_edge']==edge]]}
    finally:
        governor.close()
        # Keep the existing model resident per its configured keep_alive for the
        # following production probe; do not unload or change server/model settings.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hwnd',type=int,required=True)
    parser.add_argument('--output',type=Path,default=PROJECT_ROOT/'artifacts/vision-resolution-v4.json')
    parser.add_argument('--repeats',type=int,choices=(1,2,3),default=1)
    args = parser.parse_args()
    args.output = args.output.resolve()
    report = {'started_utc':datetime.now(timezone.utc).isoformat(),'probe_kind':'offline_in_memory_resolution_comparison',
        'real_window_capture':True,'images_saved':False,'production_latency_sample':False,
        'ground_truth':'未提供逐帧人工标注；置信度是模型自报，不能当作识别准确率',
        'first_request':'单独预热；是否加载模型以服务端load_duration为准，不预先宣称冷启动',
        'capture_groups':[],'samples':[]}
    code = 0
    try:
        asyncio.run(run(args,report))
    except (Exception,KeyboardInterrupt) as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        code = 2
        print(report['error'],file=sys.stderr,flush=True)
    finally:
        report['finished_utc']=datetime.now(timezone.utc).isoformat()
        write_report(args.output,report)
    return code


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())
