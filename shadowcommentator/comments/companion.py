"""Offline, explicitly labelled small talk; never a claim about the game screen.

This floor owns only its own pending item and ACK-based deck history. It has no
model, game-event, AI-director, ledger or database dependency.
"""
from collections import deque
import math
import random
import time
from uuid import uuid4

from ..contracts import Comment, EventType


_FRIEND = (
    '我的武功：嘴硬', '江湖这块，先摆个架势', '在下师承气氛组', '行走江湖，全靠捧场',
    '我负责嘴，你负责帅', '在下先敬空气一杯', '本门绝学：一本正经', '出门在外，门派自己编',
    '论辈分，我算气氛担当', '江湖不大，嘴硬一家', '大侠也得按时吃饭', '本人的刀法叫话多',
    '武林秘籍先看目录', '侠客的披风能报销吗', '江湖食堂几点开门', '本派主打一个排面',
    '我这嘴也算软兵器', '气势可以先赊着', '行侠仗义记得带纸巾', '人在江湖，保温杯不离手',
    '侠客也有通勤烦恼', '掌门的工位靠窗吗', '这江湖能申请双休吗', '我的内功叫自我安慰',
    '本门早课：先伸懒腰', '少侠的余额也是秘密', '出场音乐我用嘴配', '我先给自己封个堂主',
    '武林大会包不包午饭', '秘籍扉页写着别着急', '江湖礼仪：先贫两句', '本派宗旨：吃好睡好',
    '大侠的包袱也有点重', '我的轻功只存在口头', '江湖路远，零食带够', '这嘴得单独挂个门派',
)

_SPICY = (
    '嘴硬这门课，我真满分', '靠，江湖还要写周报吗', '本人的正经按秒收费', '这嘴不封个掌门可惜了',
    '我这气势，得配两碗饭', '武林段子手申请出列', '谁把侠客也拉进工作群了', '行走江湖先把班味抖掉',
    '嘴上功夫我可不谦虚', '我这人缺德但不缺席', '门派没建，口号先有了', '江湖这班，得给精神补贴',
)

_GENTLE = (
    '我在这儿陪着你', '江湖路远，慢慢来', '不用赶，按自己的节奏', '大侠也可以放松肩膀',
    '咱们慢慢逛这个江湖', '给自己留一点轻松', '陪伴这门功夫，我会', '不急，茶可以慢慢喝',
    '江湖也有温柔的一面', '我先把气氛放轻一点', '今天也照顾好自己', '歇口气不耽误当大侠',
    '听你安排，我负责陪伴', '披风很酷，舒服也重要', '日子不用每刻都绷紧', '少侠也值得一杯热茶',
)

_COACH = (
    '教练的绝学：不催人', '先把肩膀放轻松', '按你的节奏来', '休息也是训练的一部分',
    '咱们不给自己加戏', '大侠也可以伸个懒腰', '认真玩，也记得喝水', '我负责陪练嘴上功夫',
    '不用给每一分钟打分', '江湖不是考勤表', '先照顾好自己的手腕', '姿势舒服比摆谱重要',
    '教练也想要双休', '我的战术板先画个笑脸', '咱们把压力放旁边', '今天的口号：从容一点',
)


class CompanionFloor:
    def __init__(self, rng=None):
        self.pending: Comment | None = None
        self.shown_count = 0
        self.reason = '等待陪聊补位'
        self._rng = rng or random.Random()
        self._recent = deque(maxlen=24)
        self._seen = {}
        self._reserved_text = None
        self._reserved_deck = None
        self._not_before = float('-inf')
        self._last_visible_at = float('-inf')

    @staticmethod
    def eligible(config, *, observing: bool, paused: bool) -> bool:
        return bool(config.companion_enabled and observing and config.enabled and config.density>0
                    and not paused and config.benchmark_mode!='overlay')

    @staticmethod
    def _number(value):
        return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)

    @classmethod
    def _count(cls, value):
        return int(value) if cls._number(value) and value>=0 and value==int(value) else None

    @staticmethod
    def _deck(config):
        if config.personality=='温柔':
            return 'gentle',_GENTLE
        if config.personality in ('教练','战术教练'):
            return 'coach',_COACH
        if config.roast<30:
            return 'friend-soft',_FRIEND+_GENTLE
        if config.roast>=70:
            return 'friend-spicy',_FRIEND+_SPICY
        return 'friend',_FRIEND

    def _choose(self,config):
        name,deck=self._deck(config)
        if self._reserved_deck==name and self._reserved_text in deck:
            return self._reserved_text
        seen=self._seen.get(name,set())
        options=[text for text in deck if text not in seen and text not in self._recent]
        if not options:
            # Small personality decks eventually overlap the recent window. Keep
            # the latest len(deck)-1 ACKs excluded without consuming history here.
            excluded=set(list(self._recent)[-min(24,len(deck)-1):])
            options=[text for text in deck if text not in seen and text not in excluded]
            if not options:
                # Shared phrases may have been ACKed while another roast pool was
                # active. Its recent history can now contain every unconsumed item
                # in this pool. Restart only that pool's round, keeping the strict
                # recent-ACK exclusion; proposals/failures still consume no text.
                allowed=[text for text in deck if text not in excluded]
                if allowed:
                    self._seen[name]=set()
                    options=allowed
        if not options:
            return None
        self._reserved_text=self._rng.choice(options)
        self._reserved_deck=name
        return self._reserved_text

    def offer(self,config,snapshot,*,observing,paused,now=None) -> Comment | None:
        now=time.monotonic() if now is None else now
        if not self.eligible(config,observing=observing,paused=paused):
            self.cancel()
            self.reason=('陪聊保底已关闭' if not config.companion_enabled else
                         '尚未开启观察' if not observing else
                         '弹幕已暂停' if paused else
                         '弹幕显示已关闭' if not config.enabled else
                         '弹幕密度为0' if config.density<=0 else 'B模式不补陪聊')
            return None
        if not self._number(now):
            self.reason='陪聊时钟无效'
            return None
        if isinstance(snapshot,dict) and snapshot.get('window_visible') is False:
            self.cancel()
            self.reason='弹幕窗口不可见，等待恢复显示'
            return None
        if self.pending is not None:
            if now>=self.pending.expires_at:
                self.failed(self.pending.trace_id,now)
                self.reason='陪聊入场超时，退避后重试'
            else:
                self.reason='等待陪聊绘制确认'
            return None
        if now<self._not_before:
            self.reason='陪聊入场退避中'
            return None
        if not isinstance(snapshot,dict):
            self.reason='等待覆盖层状态'
            return None
        measured=snapshot.get('measured_at')
        if not self._number(measured) or not 0<=now-measured<=1:
            self.reason='覆盖层状态已过期'
            return None
        if measured<=self._last_visible_at:
            self.reason='等待展示回执后的新快照'
            return None
        visible=snapshot.get('visible_by_origin')
        pending=snapshot.get('pending_by_origin')
        if not isinstance(visible,dict) or not isinstance(pending,dict):
            self.reason='等待自动来源数量统计'
            return None
        counts=[self._count(source.get(origin,0)) for source in (visible,pending) for origin in ('ai','companion')]
        if any(count is None for count in counts):
            self.reason='自动来源数量统计无效'
            return None
        if counts[2]+counts[3]>0:
            self.reason='已有自动弹幕待入场'
            return None
        active=self._count(snapshot.get('active'))
        capacity=self._count(snapshot.get('capacity'))
        if active is None or capacity is None:
            self.reason='等待有效覆盖层容量'
            return None
        if active>=min(capacity,config.max_comments):
            self.reason='覆盖层已满，等待空位'
            return None
        if counts[0]+counts[1]>0:
            coverage=snapshot.get('coverage_seconds')
            if not self._number(coverage) or coverage<0 or coverage>2:
                self.reason='自动弹幕仍有覆盖'
                return None
        text=self._choose(config)
        if text is None:
            self.reason='等待新一轮陪聊内容'
            return None
        self.pending=Comment(text='【陪聊】'+text,style='humor',event_type=EventType.UNKNOWN,
            created_at=now,expires_at=now+5,simulated=False,trace_id='companion-'+uuid4().hex,
            scene_revision=None,origin='companion')
        self.reason='陪聊补位等待实际显示'
        return self.pending

    def visible(self,trace_id,at) -> bool:
        comment=self.pending
        if comment is None or trace_id!=comment.trace_id or not self._number(at) or at<comment.created_at:
            return False
        if at>=comment.expires_at:
            self.failed(trace_id,at)
            return False
        text=comment.text.removeprefix('【陪聊】')
        name=self._reserved_deck
        seen=self._seen.setdefault(name,set())
        seen.add(text)
        # A full deck is consumed only by ACKs, never by proposals or failures.
        size={'gentle':len(_GENTLE),'coach':len(_COACH),'friend':len(_FRIEND),
              'friend-soft':len(_FRIEND)+len(_GENTLE),'friend-spicy':len(_FRIEND)+len(_SPICY)}.get(name,1)
        if len(seen)>=size:
            seen.clear()
        self._recent.append(text)
        self.shown_count+=1
        self.pending=None
        self._reserved_text=self._reserved_deck=None
        self._last_visible_at=at
        self.reason='陪聊已实际显示'
        return True

    def failed(self,trace_id,at) -> None:
        if self.pending is None or trace_id!=self.pending.trace_id:
            return
        now=at if self._number(at) else time.monotonic()
        self.pending=None
        self._not_before=max(self._not_before,now+1)
        self.reason='陪聊未显示，退避后重试'

    def cancel(self) -> None:
        self.pending=None
        self._reserved_text=self._reserved_deck=None
        self._not_before=float('-inf')
        self._last_visible_at=float('-inf')
        self.reason='陪聊补位已取消'
