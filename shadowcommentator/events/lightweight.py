"""Cheap pixel-change triggers. These scores do not identify any semantic game event."""
import cv2
import numpy as np
from ..contracts import Frame


class LightweightEventDetector:
    def __init__(self):
        self._thumbnail = None
        self._last_trigger_at = float('-inf')
        self._evidence_at = None
        self._last_sequence = None

    def update(self, frame: Frame, previous_event=None) -> dict:
        if frame.sequence == self._last_sequence:
            return {'triggered':False,'trigger':False,'reason':'重复画面序号','score':0.0,'evidence_at':self._evidence_at or frame.captured_at}
        self._last_sequence=frame.sequence
        thumbnail=cv2.cvtColor(cv2.resize(frame.image,(96,54),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
        if self._thumbnail is None:
            self._thumbnail=thumbnail
            self._last_trigger_at=frame.captured_at
            self._evidence_at=frame.captured_at
            return {'triggered':True,'trigger':True,'reason':'首次有效画面','score':1.0,'evidence_at':frame.captured_at}
        difference=cv2.absdiff(self._thumbnail,thumbnail)
        mean_delta=float(np.mean(difference))/255
        changed_fraction=float(np.mean(difference>24))
        score=min(1.0,mean_delta*.6+changed_fraction*.4)
        self._thumbnail=thumbnail
        changed=mean_delta>.045 and changed_fraction>.12
        # A temporal gate suppresses continuous camera motion without pretending to find a player.
        triggered=changed and frame.captured_at-self._last_trigger_at>=1.5
        if triggered:
            self._last_trigger_at=frame.captured_at
            self._evidence_at=frame.captured_at
        reason=('明显像素变化，等待模型确认语义' if triggered else
                '像素变化触发冷却中' if changed else '画面变化较小')
        return {'triggered':triggered,'trigger':triggered,'reason':reason,'score':score,
                'evidence_at':self._evidence_at or frame.captured_at}
