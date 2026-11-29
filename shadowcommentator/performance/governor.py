"""NVML measurements and a hysteretic game-first governor. Never estimates game FPS."""
from collections import deque
import math
import time
from ..config import AppConfig


class PerformanceGovernor:
    def __init__(self, config: AppConfig | None = None):
        self.config = config or AppConfig()
        self.allow_inference = True
        self.interval_multiplier = 1.0
        self.resolution = (self.config.input_width,self.config.input_height)
        self.vision_edge_limit = None
        self._nvml = None
        self._handle = None
        self._error = ''
        self._high = self._low = 0
        self._constrained = False
        self._vram_hold = False
        self._vram_recovering = False
        self._warning_since = self._protection_since = self._recovery_since = None
        self._warning = False
        self._game_fps = self._baseline_fps = self._game_sampled_at = None
        self._last_sample_at = None
        self._last_target = 1.0
        self._calls = deque(maxlen=200)
        self._durations = deque(maxlen=5)
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nvml = pynvml
            self._handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception as exc:
            self._error = f'NVML 不可用：{type(exc).__name__}；GPU 数据未知，以低频模式运行'

    def record_inference(self, seconds: float):
        self._calls.append(time.monotonic())
        self._durations.append(max(0,float(seconds)))

    def update_game_performance(self, fps: float | None, baseline: float | None):
        """Accept measured game FPS and a measured baseline only, never GPU-derived guesses."""
        if fps is None or baseline is None:
            self._game_fps=self._baseline_fps=self._game_sampled_at=None
            return
        if isinstance(fps,bool) or isinstance(baseline,bool) or not all(math.isfinite(float(x)) and float(x)>0 for x in (fps,baseline)):
            raise ValueError('游戏FPS与基准必须为有限正数的真实测量值')
        self._game_fps,self._baseline_fps=float(fps),float(baseline)
        self._game_sampled_at=time.monotonic()

    def sample(self) -> dict:
        now=time.monotonic()
        used = total = utilization = None
        reason = self._error
        if self._handle is not None:
            try:
                memory = self._nvml.nvmlDeviceGetMemoryInfo(self._handle)
                used,total = memory.used/1024**3,memory.total/1024**3
                utilization = self._nvml.nvmlDeviceGetUtilizationRates(self._handle).gpu
                reason = ''
            except Exception as exc:
                reason = f'GPU 采样失败：{type(exc).__name__}；性能数据未知'
        if used is not None:
            if used >= 14:
                self._vram_hold = True
                self._vram_recovering = True
            elif used <= 13:
                self._vram_hold = False
        self.allow_inference = not self._vram_hold
        self._high = self._high+1 if utilization is not None and utilization>90 else 0
        self._low = self._low+1 if utilization is not None and utilization<=80 else 0
        def sustained(condition,attribute,seconds):
            since=getattr(self,attribute)
            if not condition:
                setattr(self,attribute,None)
                return False
            if since is None:
                setattr(self,attribute,now)
                return False
            return now-since>=seconds
        warning=sustained(utilization is not None and utilization>85,'_warning_since',3)
        protection=sustained(utilization is not None and utilization>90,'_protection_since',3)
        recovered=sustained(utilization is not None and utilization<=80,'_recovery_since',5)
        if warning:
            self._warning=True
        if protection:
            self._constrained=True
        if recovered:
            self._warning=self._constrained=False
        # The legacy five-low-sample path only releases the post-VRAM-hold recovery
        # guard. GPU warning/protection still depend on elapsed time, not call count.
        if self._vram_recovering and not self._vram_hold and (recovered or self._low>=5):
            self._vram_recovering=False
        game_fps=self._game_fps if self._game_sampled_at is not None and now-self._game_sampled_at<=15 else None
        fps_drop=100*(1-game_fps/self._baseline_fps) if game_fps is not None else None
        slow = bool(self._durations and sum(self._durations)/len(self._durations) > 10)
        base = {'高性能':0.75,'高性能模式':0.75,'平衡':1,'平衡模式':1,'低负载':2,'低负载模式':2}.get(self.config.performance_mode,1)
        target = base*max(2 if self._constrained or self._vram_recovering else 1,
                         1.25 if self._warning else 1,2 if slow else 1,2 if used is None else 1,
                         2 if fps_drop is not None and fps_drop>10 else 1)
        # Immediate throttling; recovery slews with elapsed seconds, so polling faster
        # cannot restore full speed sooner. A new lower target takes one small step.
        elapsed=max(0,now-self._last_sample_at) if self._last_sample_at is not None else 0
        recovery_step=.15 if target<self._last_target else .15*elapsed
        self.interval_multiplier = target if target >= self.interval_multiplier else max(target,self.interval_multiplier-recovery_step)
        self._last_sample_at,self._last_target=now,target
        self.resolution = (640,360) if slow or self.config.performance_mode.startswith('低负载') else (self.config.input_width,self.config.input_height)
        self.vision_edge_limit = 640 if slow or self.config.performance_mode.startswith('低负载') else None
        if self._vram_hold:
            reason = '专用显存达到 14GB，暂停新推理；降至 13GB 后恢复'
        elif self._constrained:
            reason = 'GPU 持续超过 90%，进入高负载保护'
        elif fps_drop is not None and fps_drop>10:
            reason = '实测游戏FPS相对基准下降超过 10%，降低AI频率'
        elif self._warning:
            reason = 'GPU 持续超过 85%，进入警戒'
        elif self._vram_recovering:
            reason = '显存已回落，低负载观察后逐步恢复'
        elif slow:
            reason = '模型平均耗时超过 10 秒，降低输入分辨率与调用频率'
        return {'gpu_utilization':utilization,'vram_used_gb':used,'vram_total_gb':total,
                'mode':self.config.performance_mode,'reason':reason,'allow_inference':self.allow_inference,
                'interval_multiplier':round(self.interval_multiplier,2),'resolution':self.resolution,
                'inference_ms':self._durations[-1]*1000 if self._durations else None,
                'calls_per_minute':sum(t>=now-60 for t in self._calls),'game_fps':game_fps,'game_frame_time_ms':None,
                'game_fps_drop_percent':fps_drop,'gpu_warning':self._warning,'gpu_protection':self._constrained}

    def close(self):
        if self._nvml:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
