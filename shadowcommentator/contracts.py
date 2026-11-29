"""Shared values. All transient timestamps use time.monotonic(), not wall clock."""
from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class EventType(str, Enum):
    EXPLORING = 'EXPLORING'
    COMBAT = 'COMBAT'
    BOSS_FIGHT = 'BOSS_FIGHT'
    PLAYER_HIT = 'PLAYER_HIT'
    PLAYER_DODGE = 'PLAYER_DODGE'
    PLAYER_PARRY = 'PLAYER_PARRY'
    PLAYER_DEATH = 'PLAYER_DEATH'
    BOSS_DEFEATED = 'BOSS_DEFEATED'
    SCENE_CHANGED = 'SCENE_CHANGED'
    LOADING = 'LOADING'
    MENU = 'MENU'
    UNKNOWN = 'UNKNOWN'


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    rect: tuple[int, int, int, int]


@dataclass(frozen=True)
class Frame:
    image: Any  # BGR numpy array; never persisted by default
    captured_at: float
    sequence: int
    source: str
    simulated: bool = False


@dataclass(frozen=True)
class GameEvent:
    type: EventType
    confidence: float
    confirmed: bool
    evidence: list[str] = field(default_factory=list)
    scene: str = ''
    boss_id: str | None = None
    simulated: bool = False
    occurred_at: float = field(default_factory=time.monotonic)
    first_evidence_at: float | None = None


@dataclass(frozen=True)
class Comment:
    text: str
    style: str = 'normal'
    event_type: EventType = EventType.UNKNOWN
    created_at: float = field(default_factory=time.monotonic)
    expires_at: float = field(default_factory=lambda: time.monotonic() + 12)
    simulated: bool = False
    trace_id: str = ''
    evidence_key: str = ''
    scene_revision: int | None = None
    origin: Literal['ai','companion','manual','simulation'] = 'ai'


class VisionObservation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    event_type: EventType = EventType.UNKNOWN
    confidence: float = Field(default=0, ge=0, le=1)
    evidence: list[str] = Field(default_factory=list, max_length=6)
    scene: str = Field(default='', max_length=100)
    boss_id: str | None = Field(default=None, max_length=100)
    summary: str = Field(default='', max_length=240)


class CommentResponse(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(default='', max_length=80)
    style: str = Field(default='normal', pattern='^(normal|encourage|praise|roast|humor|surprise|tense|hint|knowledge|quiet)$')


@dataclass(frozen=True)
class GroundedComment:
    text: str
    style: str = 'humor'
    fact_index: int = 0


@dataclass(frozen=True)
class AnalysisResult:
    observation: VisionObservation
    comment: CommentResponse
    t1: float
    t2: float
    t3: float
    preprocess_seconds: float = 0.0
    parse_error: str = ''
    candidates: tuple[GroundedComment, ...] = ()
