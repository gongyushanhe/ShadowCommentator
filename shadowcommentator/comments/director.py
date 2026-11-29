from collections import deque
from difflib import SequenceMatcher
import hashlib
import random
import re
import time
import unicodedata
from ..config import AppConfig
from ..contracts import Comment, EventType, GameEvent


class CommentDirector:
    def __init__(self, config: AppConfig, rng=None):
        self.config = config
        self._recent = deque(maxlen=24)
        self._last = float('-inf')
        self._shown = deque(maxlen=300)
        self._important_shown = deque(maxlen=60)
        self._committed = deque(maxlen=256)
        self._evidence_shown = deque(maxlen=300)
        self.last_decision = {'accepted':False,'reason':'没有值得评论的事件','cooldown_remaining':0.0}
        self.rng = rng or random.Random()

    @staticmethod
    def normalize(text):
        return re.sub(r'[\W_]+','',text.casefold())

    @staticmethod
    def evidence_key_for(evidence) -> str:
        """Canonicalize current facts only, independently of event labels/identities."""
        facts = {re.sub(r'[\W_]+','',unicodedata.normalize('NFKC',fact).casefold())
                 for fact in evidence if isinstance(fact,str) and fact.strip()}
        facts.discard('')
        if not facts:
            return ''
        return 'facts-v1:'+hashlib.sha256('\n'.join(sorted(facts)).encode('utf-8')).hexdigest()

    def cooldown_for(self, kind: EventType, *, cinematic: bool = False) -> float:
        if self.config.target_visible>0 and not cinematic and kind not in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED):
            return 1.0
        base = {EventType.EXPLORING:52.5,EventType.COMBAT:20,EventType.PLAYER_HIT:20,
                EventType.BOSS_FIGHT:12.5,EventType.SCENE_CHANGED:45,
                EventType.MENU:90,EventType.LOADING:90,EventType.UNKNOWN:52.5}.get(kind,20)
        if cinematic:
            base = max(base,90)
        return max(2,base*74/max(1,self.config.density))

    @staticmethod
    def _identity(comment):
        return (comment.trace_id,comment.created_at,comment.text)

    def decide(self, comment: Comment, active_count: int = 0, *, event: GameEvent | None = None,
               allow_unknown: bool = False, grounded: bool = False, confirmed: bool = False) -> dict:
        """Evaluate without consuming cooldown/quota. Only commit after actual visibility ACK."""
        now = time.monotonic()
        def result(accepted,reason,remaining=0):
            decision={'accepted':accepted,'reason':reason,'cooldown_remaining':max(0,remaining)}
            self.last_decision=decision
            return decision
        if comment.origin == 'companion':
            return result(False,'本地陪聊由独立通道处理')
        if not self.config.enabled or self.config.density == 0:
            return result(False,'自动弹幕已关闭')
        if now > comment.expires_at:
            return result(False,'输出过期')
        if not comment.text.strip():
            return result(False,'没有值得评论的事件')
        if active_count >= self.config.max_comments:
            return result(False,'覆盖层已满')
        if comment.style=='hint' and not self.config.hints:
            return result(False,'游戏提示已关闭')
        if event is not None:
            confirmed = event.confirmed
            valid_facts=any(isinstance(fact,str) and bool(fact.strip()) for fact in event.evidence)
            valid_confidence=isinstance(event.confidence,(int,float)) and not isinstance(event.confidence,bool) and .35<=event.confidence<=1
            # Every observed event needs grounding. COMBAT or another plausible
            # enum label is never a substitute for facts, even when not UNKNOWN.
            if not comment.simulated and not (valid_facts and valid_confidence):
                return result(False,'置信度不足（缺少有效画面事实或低于35%）')
            grounded = grounded and valid_facts and valid_confidence
        kind = comment.event_type
        if kind == EventType.UNKNOWN and not comment.simulated:
            if not allow_unknown or not grounded:
                return result(False,'置信度不足' if allow_unknown else '没有值得评论的事件')
        if kind in (EventType.MENU,EventType.LOADING) and not comment.simulated:
            return result(False,'没有值得评论的事件（菜单或加载）')
        important = confirmed and kind in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED)
        if kind in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED) and not (confirmed or comment.simulated):
            return result(False,'置信度不足（重要事件尚未确认）')
        cinematic = bool(event and any(word in ' '.join(event.evidence) for word in ('剧情','过场','演出','cutscene')))
        cooldown = 2 if important else self.cooldown_for(kind,cinematic=cinematic)
        remaining = cooldown-(now-self._last)
        if remaining>0:
            return result(False,'冷却中',remaining)
        normalized = self.normalize(comment.text)
        if any(SequenceMatcher(None,normalized,old).ratio() >= 0.78 for old in self._recent):
            return result(False,'内容重复')
        if comment.evidence_key and not important:
            if self.config.target_visible>0:
                topic_count=sum(key==comment.evidence_key and 0<=now-shown_at<12 for key,shown_at in self._evidence_shown)
                if topic_count>=3:
                    return result(False,'画面主题达到12秒内3条上限')
            elif any(key==comment.evidence_key and 0<=now-shown_at<120 for key,shown_at in self._evidence_shown):
                return result(False,'画面主题重复（120秒内相同事实）')
        minute = sum(t>=now-60 for t in self._shown)
        ten_minutes = sum(t>=now-600 for t in self._shown)
        minute_limit=max(1,round(3*self.config.density/74))
        ten_minute_limit=max(1,round(15*self.config.density/74))
        if self.config.target_visible>0 and not important:
            minute_limit=max(minute_limit,4*self.config.target_visible)
            ten_minute_limit=max(ten_minute_limit,40*self.config.target_visible)
        if important:
            # Consequential events may exceed ordinary quotas only a bounded amount.
            important_minute=sum(t>=now-60 for t in self._important_shown)
            important_ten=sum(t>=now-600 for t in self._important_shown)
            if important_minute>=2 or important_ten>=4 or minute>=minute_limit+1 or ten_minutes>=ten_minute_limit+2:
                return result(False,'重要事件发言上限')
        elif minute>=minute_limit or ten_minutes>=ten_minute_limit:
            return result(False,'发言频率上限')
        if not important and self.rng.random()>self.config.density/100:
            return result(False,'保持沉默（发言概率）')
        if kind == EventType.BOSS_FIGHT and len(comment.text)>30:
            return result(False,'战斗评论过长')
        return result(True,'允许发送')

    def commit(self, comment: Comment, shown_at: float | None = None):
        """Consume budget only for an actually rendered comment; call once per ACK."""
        if comment.origin == 'companion':
            return False
        now = time.monotonic() if shown_at is None else float(shown_at)
        identity=self._identity(comment)
        if identity in self._committed:
            return False
        self._committed.append(identity)
        important=comment.event_type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED)
        self._last=now
        self._shown.append(now)
        self._recent.append(self.normalize(comment.text))
        if important:
            self._important_shown.append(now)
        elif comment.evidence_key:
            self._evidence_shown.append((comment.evidence_key,now))
        return True

    def rollback(self, comment: Comment):
        # decide consumes no budget, so failed submissions need no state rollback.
        pass

    def accept(self, comment: Comment, active_count: int = 0) -> bool:
        # Trusted legacy compatibility: callers supply no observation/event or
        # visibility ACK. The realtime path must use decide(event=...)+commit().
        accepted=self.decide(comment,active_count)['accepted']
        if accepted:
            self.commit(comment)
        return accepted
