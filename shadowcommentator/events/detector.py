"""Conservative semantic confirmation. Darkness and enemy disappearance are never rules."""
from ..contracts import EventType, Frame, GameEvent, VisionObservation
from .lightweight import LightweightEventDetector


class GameEventDetector:
    def __init__(self):
        self._candidate = None
        self._last_frame = None
        self._latched = None
        self._seen_boss: str | None = None
        self._candidate_since = None
        self._lightweight = LightweightEventDetector()

    def inspect_frame(self, frame: Frame) -> dict:
        return self._lightweight.update(frame)

    def reset(self):
        self.__init__()

    def update(self, observation: VisionObservation, frame: Frame) -> GameEvent | None:
        kind = observation.event_type
        evidence = observation.evidence
        confident = observation.confidence >= 0.8 and bool(evidence)
        if kind in (EventType.PLAYER_DODGE, EventType.PLAYER_PARRY):
            # A sampled frame is not adequate temporal evidence for these rapid movements.
            kind, confident = EventType.UNKNOWN, False
        if observation.confidence < 0.55:
            kind = EventType.UNKNOWN
        key = (kind, observation.scene, observation.boss_id)
        critical = kind in (EventType.PLAYER_DEATH, EventType.BOSS_DEFEATED)
        first_evidence_at = frame.captured_at
        if kind == EventType.BOSS_FIGHT and confident and observation.boss_id:
            self._seen_boss = observation.boss_id
        if critical:
            if self._candidate == key and self._candidate_since is not None:
                first_evidence_at = self._candidate_since
            previous = self._last_frame
            has_temporal_evidence = previous is not None and frame.sequence != previous.sequence and 0.2 <= frame.captured_at-previous.captured_at <= 30
            # Require explicit on-screen death/victory evidence, not mere disappearance/darkness.
            text = ' '.join(evidence).lower()
            if kind == EventType.PLAYER_DEATH:
                explicit = any(word in text for word in ('死亡','重试','复活','you died','death','retry'))
            else:
                # Rewards, red light or a missing enemy do not prove a win. With
                # no verified identity we confirm only an explicit victory notice,
                # never the death/defeat of a particular named boss.
                explicit = (any(word in text for word in ('胜利','击败','victory','defeated','you win'))
                            and any(marker in text for marker in ('文字','字样','提示','结算','屏幕显示','画面显示','text','screen','banner','message')))
            explicit = explicit and not any(word in text for word in ('没有','未见','不确定','疑似','可能','仅变暗','仅消失',
                '未击败','未胜利','未获胜','未出现','未显示','尚未','并未','不是胜利','no death','no victory','not victory','not defeated','not won'))
            confirmed = confident and explicit and self._candidate == key and has_temporal_evidence
            if kind == EventType.BOSS_DEFEATED and observation.boss_id is not None:
                # Trusted legacy callers with an independently known identity
                # must still match the previously observed boss. Unknown/mismatched
                # names do not fall back to the anonymous victory-notice path.
                confirmed = confirmed and bool(observation.boss_id) and observation.boss_id == self._seen_boss
            if self._latched == kind:
                self._last_frame = frame
                return None
            if confirmed:
                self._latched = kind
            self._candidate = key if confident and explicit else None
            self._candidate_since = first_evidence_at if self._candidate else None
        else:
            confirmed = confident and kind != EventType.UNKNOWN
            self._candidate = None
            self._candidate_since = None
            if confirmed and kind in (EventType.EXPLORING,EventType.COMBAT,EventType.BOSS_FIGHT,EventType.SCENE_CHANGED):
                self._latched = None
        self._last_frame = frame
        return GameEvent(kind, observation.confidence, confirmed, list(evidence), observation.scene,
                         observation.boss_id if confident else None, frame.simulated, frame.captured_at, first_evidence_at)
