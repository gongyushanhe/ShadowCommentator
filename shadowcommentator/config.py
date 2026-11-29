"""Validated local configuration; writes replace atomically, corrupt files survive for recovery."""
import json
import logging
import os
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


DEFAULT_OLLAMA_URL = 'http://127.0.0.1:15000'


def normalize_ollama_url(value: str) -> str:
    """Accept a loopback service root or /api, store one canonical origin."""
    from urllib.parse import urlparse
    value = value.strip()
    parsed = urlparse(value)
    if (parsed.scheme != 'http' or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
            or parsed.username is not None or parsed.password is not None
            or parsed.path.rstrip('/') not in ('', '/api') or parsed.params
            or parsed.query or parsed.fragment or any(c.isspace() for c in value)):
        raise ValueError('Ollama 地址须为本机 HTTP 服务根地址或 /api，例如 http://127.0.0.1:15000')
    port = parsed.port  # Also rejects invalid and out-of-range ports.
    if port == 0 or parsed.netloc.endswith(':'):
        raise ValueError('Ollama 端口必须在 1～65535 之间')
    host = '[::1]' if parsed.hostname == '::1' else '127.0.0.1'
    return f'http://{host}' + (f':{port}' if port is not None else '')


class AppConfig(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra='ignore')
    ai_mode: Literal['local', 'deepseek'] = 'local'
    cloud_streaming: bool = True
    cloud_image_long_edge: Literal[800, 960, 1080, 1280] = 960
    cloud_interval_seconds: float = Field(default=15, ge=2, le=3600)
    cloud_limit_per_minute: int = Field(default=4, ge=1, le=60)
    cloud_limit_per_hour: int = Field(default=60, ge=1, le=3600)
    cloud_limit_per_day: int = Field(default=200, ge=1, le=10000)
    cloud_daily_budget_cny: float = Field(default=10, gt=0, le=100000)
    cloud_stop_on_budget: bool = False
    density: int = Field(default=74, ge=0, le=100)
    font_size: int = Field(default=26, ge=12, le=48)
    opacity: int = Field(default=90, ge=10, le=100)
    speed: int = Field(default=140, ge=30, le=500)
    max_comments: int = Field(default=12, ge=1, le=40)
    # Zero retains the original paced single-comment policy.
    target_visible: int = Field(default=0, ge=0, le=12)
    companion_enabled: bool = True
    vision_focus: Literal['full', 'action'] = 'full'
    monitor_index: int = Field(default=0, ge=0)
    overlay_follow_game: bool = True
    overlay_monitor_device: str = ''
    remote_streaming: bool = False
    target_hwnd: int = Field(default=0, ge=0)
    model: str = Field(default='qwen3-vl:2b-instruct', min_length=1, max_length=100)
    capture_backend: Literal['auto', 'wgc', 'mss'] = 'auto'
    # Only set by the current GUI window's native affinity readback; never trusted from disk.
    capture_exclusion_verified: bool = False
    benchmark_mode: Literal['normal', 'overlay', 'ai'] = 'normal'
    analysis_interval: float = Field(default=8, ge=1, le=120)
    capture_fps: float = Field(default=2, ge=.2, le=10)
    realtime_min_interval: float = Field(default=2, ge=.5, le=30)
    vision_long_edge: int = Field(default=896, ge=320, le=1920)
    model_keep_alive: str = Field(default='10m', pattern=r'^\d+[smh]$')
    latency_sample_kind: Literal['unverified', 'real_game'] = 'unverified'
    roast: int = Field(default=45, ge=0, le=100)
    spoilers: bool = False
    hints: bool = True
    personality: str = '损友'
    performance_mode: str = '平衡'
    enabled: bool = True
    ollama_url: str = DEFAULT_OLLAMA_URL
    # Distinguishes the old hard-coded default from a newly saved explicit 11434.
    ollama_url_version: int = Field(default=1, ge=1)
    request_timeout: float = Field(default=45, ge=2, le=180)
    context_length: int = Field(default=4096, ge=1024, le=16384)
    max_tokens: int = Field(default=128, ge=64, le=1024)
    temperature: float = Field(default=0.7, ge=0, le=2)
    input_width: int = Field(default=960, ge=320, le=1920)
    input_height: int = Field(default=540, ge=180, le=1080)
    roi: tuple[float, float, float, float] | None = None
    frame_max_age: float = Field(default=12, ge=2, le=60)
    comment_ttl: float = Field(default=12, ge=2, le=60)
    personality_parameters: dict[str, float] = Field(default_factory=lambda: {'encourage': 0.3, 'humor': 0.3, 'roast': 0.2, 'quiet': 0.2})

    @field_validator('ollama_url')
    @classmethod
    def local_only(cls, value):
        return normalize_ollama_url(value)

    @field_validator('roi')
    @classmethod
    def valid_roi(cls, value):
        if value is not None:
            x, y, w, h = value
            if x < 0 or y < 0 or w <= 0 or h <= 0 or x+w > 1 or y+h > 1:
                raise ValueError('ROI 必须为归一化 x,y,w,h 且位于画面内')
        return value


class ConfigStore:
    def __init__(self, data_dir: Path):
        self.directory = Path(data_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'settings.json'

    def load(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        try:
            loaded = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if not isinstance(loaded, dict):
                raise ValueError('配置必须为JSON对象')
            if 'ollama_url_version' not in loaded:
                previous_url = loaded.get('ollama_url')
                if isinstance(previous_url, str) and normalize_ollama_url(previous_url) in (
                        'http://127.0.0.1:11434', 'http://[::1]:11434'):
                    loaded['ollama_url'] = DEFAULT_OLLAMA_URL
            loaded['capture_exclusion_verified'] = False
            return AppConfig.model_validate(loaded)
        except (ValueError, OSError):
            logging.exception('配置无法读取；使用安全默认值，原文件保留')
            return AppConfig()

    def save(self, config: AppConfig) -> None:
        config = AppConfig.model_validate(config.model_dump())
        temporary = self.path.with_suffix('.json.tmp')
        temporary.write_text(config.model_dump_json(indent=2, exclude={'capture_exclusion_verified'}), encoding='utf-8')
        os.replace(temporary, self.path)
