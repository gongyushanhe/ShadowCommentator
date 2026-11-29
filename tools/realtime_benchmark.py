"""Observe an explicitly selected real game through the production pipeline.

No simulated events, forced comments, cooldown bypass or screenshots saved.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import os
import sqlite3
import shutil
import hashlib

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from shadowcommentator.app.main import ApplicationController
from shadowcommentator.capture import enumerate_windows
from shadowcommentator.config import ConfigStore


def occupancy_summary(points, target, *, origin=None):
    """Time weighted application visibility; no claims about physical scanout."""
    observed=met=0.
    unclassified=0.
    reasons={}
    def visible(point):
        occupancy=point.get('occupancy',{})
        if origin is None:
            return occupancy.get('visible',0)
        counts=occupancy.get('visible_by_origin')
        if not isinstance(counts,dict):
            return None
        return sum(counts.get(key,0) for key in ('ai','companion')) if origin=='automatic' else counts.get(origin,0)
    for before,after in zip(points,points[1:]):
        duration=max(0.,after['elapsed']-before['elapsed'])
        observed+=duration
        count=visible(before)
        if count is None:
            unclassified+=duration
        if target>0 and count is not None and count>=target:
            met+=duration
        else:
            why=before.get('shortfall_reason','unknown')
            reasons[why]=reasons.get(why,0.)+duration
    return {'target':target,'observed_seconds':observed,'target_met_seconds':met,
            'target_met_fraction':met/observed if observed and target>0 else None,
            'maximum_visible':max((visible(p) or 0 for p in points),default=0),
            'origin':origin or 'all','unclassified_seconds':unclassified,
            'shortfall_seconds':reasons,
            'measurement':'sampled application visible glyph intersections; includes initial fill'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hwnd',required=True,type=int)
    parser.add_argument('--seconds',type=int,default=900)
    parser.add_argument('--visible-samples',type=int,default=30)
    parser.add_argument('--target-visible',type=int,choices=range(13),default=None,
                        help='仅在隔离测试目录设置可见目标，不更改正式配置')
    parser.add_argument('--output',type=Path,default=Path('artifacts/realtime-v4'))
    args=parser.parse_args()
    windows={w.hwnd:w for w in enumerate_windows()}
    if args.hwnd not in windows:
        parser.error('需要当前存在的实际游戏 HWND，不能猜测或回退整个桌面')
    args.output.mkdir(parents=True,exist_ok=True)
    current=ConfigStore(Path(__file__).resolve().parents[1]/'data').load()
    # Keep every existing user preference, personality, model, density and TTL.
    config=current.model_copy(update={'target_hwnd':args.hwnd,'capture_backend':'wgc',
        'overlay_follow_game':True,'latency_sample_kind':'real_game','benchmark_mode':'normal'})
    if args.target_visible is not None:
        config.target_visible=args.target_visible
    ConfigStore(args.output).save(config)
    source_data=Path(__file__).resolve().parents[1]/'data'
    if (source_data/'memory.sqlite3').exists() and not (args.output/'memory.sqlite3').exists():
        source=sqlite3.connect('file:'+ (source_data/'memory.sqlite3').resolve().as_posix()+'?mode=ro',uri=True)
        destination=sqlite3.connect(args.output/'memory.sqlite3')
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
    if (source_data/'knowledge.json').exists() and not (args.output/'knowledge.json').exists():
        shutil.copy2(source_data/'knowledge.json',args.output/'knowledge.json')
    app=QApplication([])
    controller=ApplicationController(app,args.output,show_panel=False)
    (args.output/'process.json').write_text(json.dumps({'pid':os.getpid(),'panel_hwnd':int(controller.panel.winId())}),encoding='utf-8')
    began=time.monotonic()
    report={'started_utc':datetime.now(timezone.utc).isoformat(),'hwnd':args.hwnd,
            'title':windows[args.hwnd].title,'duration_limit':args.seconds,
            'density':config.density,'model':config.model,'url':config.ollama_url,
            'comment_ttl':config.comment_ttl,'frame_max_age':config.frame_max_age,
            'target_visible':config.target_visible,'vision_focus':config.vision_focus,
            'synthetic':False,'forced_comments':False,'images_saved':False,
            'context':'snapshot of existing user memory/knowledge; original data is never reset',
            'presentation_evidence':'first intersecting application paint, not physical scanout'}
    source_root=Path(__file__).resolve().parents[1]
    report['source_hashes']={str(p.relative_to(source_root)):hashlib.sha256(p.read_bytes()).hexdigest()
                             for p in (source_root/'shadowcommentator').rglob('*.py')}
    progress=[]
    def sample():
        ledger=controller.runtime.ledger
        if ledger is None:
            return
        summary=ledger.summary('real_game')
        location=controller.overlay.location_status()
        point={'elapsed':round(time.monotonic()-began,2),'counts':summary['counts'],
               'visible_inferences':summary['visible_inferences'],
               'p50':summary['latency']['p50'],'p95':summary['latency']['p95'],
               'why_silent':controller.runtime.why_silent,'location':location,
               'occupancy':controller.overlay.occupancy_status(),
               'target_visible':config.target_visible,
               'queued_comments':len(controller.runtime.candidate_queue),
               'shortfall_reason':controller.panel._status.get('shortfall_reason',controller.runtime.shortfall_reason),
               'scene_revision':getattr(controller.runtime,'scene_revision',0),
               'companion_shown':getattr(getattr(controller,'companion_floor',None),'shown_count',0),
               'gpu':controller.panel._status.get('gpu'),'vram':controller.panel._status.get('memory')}
        progress.append(point)
        print(json.dumps(point,ensure_ascii=True),flush=True)
        (args.output/'progress.json').write_text(json.dumps(progress,ensure_ascii=False,indent=2),encoding='utf-8')
        if summary['visible_inferences']>=args.visible_samples or time.monotonic()-began>=args.seconds or (args.output/'stop-request').exists():
            report.update(summary=summary,elapsed_seconds=time.monotonic()-began,
                          occupancy=occupancy_summary(progress,config.target_visible,origin='ai'),
                          continuity=occupancy_summary(progress,1,origin='automatic'),
                          enough_visible_samples=summary['visible_inferences']>=30,
                          p95_target_pass=summary['target_pass'],last_location=location)
            (args.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            app.quit()
    timer=QTimer()
    timer.setInterval(1000)
    timer.timeout.connect(sample)
    timer.start()
    QTimer.singleShot(1000,lambda:controller.action('start_capture',{}))
    app.exec()
    if controller.runtime.ledger:
        report['final_summary']=controller.runtime.ledger.summary('real_game')
        report['occupancy']=occupancy_summary(progress,config.target_visible,origin='ai')
        report['continuity']=occupancy_summary(progress,1,origin='automatic')
        (args.output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
