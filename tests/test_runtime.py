"""Worker integration checks: cancellation boundaries and actual low-load input."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
import time

import numpy as np

from shadowcommentator.app.runtime import Runtime
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import Comment, EventType, Frame, GameEvent, VisionObservation


def make_runtime(config=None):
    emissions = []
    signals = SimpleNamespace(status=SimpleNamespace(emit=emissions.append),
                              comment=SimpleNamespace(emit=emissions.append))
    runtime = Runtime(config or AppConfig(density=100), Path("unused"), signals)
    runtime.capture = SimpleNamespace(running=True, set_fps=lambda fps: None)
    runtime.governor = SimpleNamespace(resolution=(640, 360), allow_inference=True,
                                      record_inference=lambda seconds: None)
    records = []
    runtime.memory = SimpleNamespace(record_event=records.append,
                                     context=lambda *a: "", record_comment=records.append)
    runtime.knowledge = SimpleNamespace(format_context=lambda *a, **kw: "")
    runtime.personality = SimpleNamespace(prompt=lambda event: "陪玩测试")
    runtime.director = SimpleNamespace(accept=lambda *a: True)
    return runtime, records, emissions


def test_stop_invalidates_pending_observation_before_memory():
    async def case():
        runtime, records, emissions = make_runtime()
        entered, finish = asyncio.Event(), asyncio.Event()

        async def observe(frame, context=""):
            entered.set()
            await finish.wait()
            return VisionObservation(event_type=EventType.PLAYER_DEATH, confidence=.95,
                                     evidence=["死亡文字"])

        runtime.vision = SimpleNamespace(observe=observe)
        runtime.detector = SimpleNamespace(update=lambda *a: (_ for _ in ()).throw(AssertionError("过期观察不得进入事件判定")))
        frame = Frame(np.zeros((540, 960, 3), np.uint8), time.monotonic(), 1, "test", True)
        task = asyncio.create_task(runtime._analyze(frame, 0))
        await entered.wait()
        runtime.generation += 1
        runtime.capture.running = False
        finish.set()
        await task
        assert not records
        assert runtime.dropped_results == 1
    asyncio.run(case())


def test_density_zero_keeps_observation_and_uses_governed_resolution():
    async def case():
        runtime, records, _ = make_runtime(AppConfig(density=0))
        shapes = []

        async def observe(frame, context=""):
            shapes.append(frame.image.shape)
            return VisionObservation(event_type=EventType.EXPLORING, confidence=.9, evidence=["场景"])

        async def generate(*a, **kw):
            raise AssertionError("密度0不得请求评论生成")

        event = GameEvent(EventType.EXPLORING, .9, True, ["可见场景"])
        runtime.vision = SimpleNamespace(observe=observe, generate=generate)
        runtime.detector = SimpleNamespace(update=lambda *a: event)
        frame = Frame(np.zeros((540, 960, 3), np.uint8), time.monotonic(), 1, "test")
        await runtime._analyze(frame, 0)
        assert shapes == [(360, 640, 3)]
        assert records == [event]
    asyncio.run(case())


def test_late_generated_comment_never_displays_or_persists():
    async def case():
        runtime, records, emissions = make_runtime()
        event = GameEvent(EventType.EXPLORING, .9, True, ["场景"])

        async def observe(*a, **kw):
            return VisionObservation(event_type=EventType.EXPLORING, confidence=.9, evidence=["场景"])

        async def generate(*a, **kw):
            runtime.generation += 1
            return Comment("迟到评论", event_type=EventType.EXPLORING)

        runtime.vision = SimpleNamespace(observe=observe, generate=generate)
        runtime.detector = SimpleNamespace(update=lambda *a: event)
        frame = Frame(np.zeros((540, 960, 3), np.uint8), time.monotonic(), 1, "test")
        await runtime._analyze(frame, 0)
        assert records == [event]
        assert all(not isinstance(x, Comment) for x in emissions)
    asyncio.run(case())


def test_queued_start_cannot_restart_after_synchronous_stop(monkeypatch):
    async def case():
        runtime, _, _ = make_runtime()
        runtime.capture.stop = lambda: setattr(runtime.capture, "running", False)
        runtime.send("start_capture")
        action, payload = runtime.commands.get_nowait()
        runtime.send("stop_capture")

        def must_not_create(*a):
            raise AssertionError("已停止的旧排队请求不得创建CaptureManager")

        monkeypatch.setattr("shadowcommentator.app.runtime.CaptureManager", must_not_create)
        await runtime._command(action, payload)
        assert not runtime.capture.running
        assert not runtime.capture_requested.is_set()
    asyncio.run(case())


def test_policy_change_invalidates_inflight_and_gui_queued_comments():
    from shadowcommentator.app.main import ApplicationController
    runtime, _, _ = make_runtime()
    old = runtime.generation
    runtime.send("settings_changed", AppConfig(spoilers=False).model_dump())
    assert runtime.generation > old
    controller = ApplicationController.__new__(ApplicationController)
    controller.runtime = runtime
    controller.overlay = SimpleNamespace(add_comment=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("旧政策评论不可显示")))
    controller.display_comment((old, Comment("旧请求的秘密", style="knowledge")))


def test_benchmark_b_never_creates_capture(monkeypatch):
    async def case():
        runtime, _, _ = make_runtime(AppConfig(benchmark_mode="overlay"))
        runtime.send("start_capture")
        action, payload = runtime.commands.get_nowait()
        def fail(*a):
            raise AssertionError("B 模式不得创建采集或触发模型")
        monkeypatch.setattr("shadowcommentator.app.runtime.CaptureManager", fail)
        runtime.vision = SimpleNamespace(check=fail)
        await runtime._command(action, payload)
    asyncio.run(case())


def test_settings_then_immediate_start_uses_new_epoch(monkeypatch):
    async def case():
        runtime, _, _ = make_runtime(AppConfig(benchmark_mode="overlay"))
        runtime.capture.stop = lambda: setattr(runtime.capture, "running", False)
        created = []
        class Capture:
            def __init__(self, config):
                created.append(config)
                self.running = False
            def start(self): self.running = True
            def stop(self): self.running = False
        monkeypatch.setattr("shadowcommentator.app.runtime.CaptureManager", Capture)
        async def check(): pass
        runtime._check_model = check
        runtime.send("settings_changed", AppConfig(benchmark_mode="ai", target_hwnd=123).model_dump())
        runtime.send("start_capture")
        while not runtime.commands.empty():
            await runtime._command(*runtime.commands.get_nowait())
        assert len(created) == 1
        assert created[0].target_hwnd == 123
        assert runtime.capture.running
        assert runtime.config.benchmark_mode == "ai"
    asyncio.run(case())
