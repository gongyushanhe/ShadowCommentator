"""Conservative pixel revision rules, not semantic scene or action recognition."""
import hashlib
import cv2
import numpy as np


def describe_source(frame):
    image=cv2.resize(frame.image,(64,36),interpolation=cv2.INTER_AREA)
    return {'thumbnail_sha256':hashlib.sha256(image.tobytes()).hexdigest()[:16],
            'width':frame.image.shape[1],'height':frame.image.shape[0],
            'sequence':frame.sequence,'captured_at':frame.captured_at}


class VisualRevisionDetector:
    """A large structural change must settle across two distinct current frames."""
    def __init__(self):
        self.reference=None
        self.candidate=None
        self.candidate_at=None
        self.last_sequence=None
        self.last_revision_at=float('-inf')
        self.settled_candidate=None
        self.settled_at=None
        self.settled_count=0

    def _clear_settled(self):
        self.settled_candidate=None
        self.settled_at=None
        self.settled_count=0

    def _confirm(self,current,frame,reason,structure,fraction,color):
        self.reference=current
        self.candidate=None
        self.candidate_at=None
        self._clear_settled()
        self.last_revision_at=frame.captured_at
        return {'changed':True,'reason':reason,'structure_delta':structure,
                'changed_fraction':fraction,'color_delta':color}

    @staticmethod
    def features(frame):
        small=cv2.resize(frame.image,(64,36),interpolation=cv2.INTER_AREA).astype(np.float32)
        gray=cv2.cvtColor(small,cv2.COLOR_BGR2GRAY)/255
        # Subtracting brightness and normalizing contrast ignores a uniform exposure
        # change. Chroma ratios also ignore global intensity where pixels do not clip.
        structure=(gray-float(gray.mean()))/max(.04,float(gray.std()))
        color=small/np.maximum(small.sum(axis=2,keepdims=True),1)
        return structure,color

    @staticmethod
    def distance(left,right):
        difference=np.abs(left[0]-right[0])
        return float(difference.mean()),float(np.mean(difference>.8)),float(np.mean(np.max(np.abs(left[1]-right[1]),axis=2)))

    def update(self,frame):
        if frame.sequence==self.last_sequence:
            return {'changed':False,'reason':'重复画面序号'}
        self.last_sequence=frame.sequence
        current=self.features(frame)
        if self.reference is None:
            self.reference=current
            return {'changed':False,'reason':'建立当前画面参考'}
        structure,fraction,color=self.distance(self.reference,current)
        far=fraction>=.55 and structure>=.75 and (color>=.10 or structure>=1.10)
        if frame.captured_at-self.last_revision_at<4:
            self.candidate=None
            self.candidate_at=None
            self._clear_settled()
            return {'changed':False,'reason':'持续视觉变化确认冷却中'}
        if not far:
            self.candidate=None
            self.candidate_at=None
        hard_reason='未形成持续大范围结构变化'
        if far and self.candidate is not None:
            stable,_,chroma=self.distance(self.candidate,current)
            elapsed=frame.captured_at-self.candidate_at
            if stable<=.28 and chroma<=.08 and .4<=elapsed<=3:
                return self._confirm(current,frame,'两帧持续大范围画面变化（像素规则）',structure,fraction,color)
            if stable<=.28 and chroma<=.08 and 0<elapsed<.4:
                hard_reason='等待第二帧稳定变化达到0.4秒'
            else:
                self.candidate=current
                self.candidate_at=frame.captured_at
                hard_reason='疑似大范围变化，等待稳定后续帧'
        elif far:
            self.candidate=current
            self.candidate_at=frame.captured_at
            hard_reason='疑似大范围变化，等待稳定后续帧'

        # Gray architecture can change composition without changing its palette.
        # Keep this slower path independent of the original hard-cut candidate.
        if structure<.60 or fraction<.30:
            self._clear_settled()
            return {'changed':False,'reason':hard_reason}
        if self.settled_candidate is not None:
            stable,_,chroma=self.distance(self.settled_candidate,current)
            elapsed=frame.captured_at-self.settled_at
            if stable<=.12 and chroma<=.04 and 0<elapsed<=6:
                self.settled_count+=1
                if self.settled_count>=3 and elapsed>=1:
                    return self._confirm(current,frame,'持续停稳的明显构图变化（像素规则）',structure,fraction,color)
                return {'changed':False,'reason':'构图变化等待至少3帧且持续1秒停稳'}
        # Restart on instability or expiry. Always compare to this fixed first
        # candidate, never just the previous frame of a slowly moving camera.
        self.settled_candidate=current
        self.settled_at=frame.captured_at
        self.settled_count=1
        return {'changed':False,'reason':'疑似明显构图变化，等待多帧持续停稳'}
