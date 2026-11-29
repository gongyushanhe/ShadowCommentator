import json
import re
from ..config import AppConfig
from ..contracts import EventType, GameEvent


class PersonalityEngine:
    _MEME_ANGLES = (
        '武侠片场的轻巧反差',
        '虚张声势之后的嘴硬反转',
        '旁观者起哄但不抢戏',
        '古装喜剧的一本正经狡辩',
        '熟人拆台后的善意收尾',
        '日常生活与武侠场面的反差',
    )

    def __init__(self, config: AppConfig):
        self.config = config

    def style_prompt(self, *, variation: int = 0) -> str:
        """Expression rules only: no old event, scene, identity or generated prose."""
        name = self.config.personality
        if name == '损友':
            angle = self._MEME_ANGLES[variation % len(self._MEME_ANGLES)]
            tone = ('像坐在旁边的熟人损友，短、欠、好笑，敢吐槽和嘲讽。'
                    '可玩影视剧短梗、反差和夸张，不必每句有攻略价值。'
                    f'本次采用{angle}的表达方向，围绕当前可见细节自己组织短句，不套台词模板。')
            if self.config.roast >= 70:
                tone += '允许偶尔说卧槽、我靠等口头粗话；嘴臭要有笑点，别每句只剩骂人。'
            elif self.config.roast >= 30:
                tone += '犀利调侃和嘴硬反转为主，少用粗话。'
            else:
                tone += '轻损、俏皮，不用粗话，不挖苦玩家。'
        else:
            tone = {'温柔':'温暖轻松，轻巧接梗，别嘴臭或挖苦玩家。',
                    '教练':'清楚简短，可轻松接梗，具体指导必须有依据。',
                    '战术教练':'清楚简短，可轻松接梗，具体指导必须有依据。',
                    '冷面吐槽':'冷面、极短、干巴反转，少说话，不连续骂人。'}.get(
                        name, '自然、有趣的中文朋友口吻，允许短促玩梗。')
        return (f'表达人格：{name}，嘲讽强度{self.config.roast}/100。{tone}'
                't优先4到10个汉字，尽量不超过20字，一句就收。'
                '每句至少围绕当前f里的一个具体可见主体、动作、特效或UI；别离开画面单念梗。'
                '少念背景颜色和物体清单，不解释梗，不写出处或长段台词。'
                '玩梗用humor、roast或surprise等风格，不标成knowledge攻略。'
                '影视梗只是娱乐表达，不是游戏人物、剧情、操作或胜负的事实；f/e/c/b继续按当前画面如实填写。'
                '看不清具体操作时可以吐槽气氛，不声称玩家刚闪避、受伤、死亡或获胜。')

    def concise_comment(self, text: str) -> str:
        """Keep the friend's punchline short when the small model rambles."""
        text = ' '.join(text.split())
        if self.config.personality != '损友' or len(text) <= 20:
            return text
        for boundary in re.finditer(r'[，,。！？!?；;]', text[:20]):
            if boundary.start() >= 4:
                return text[:boundary.end()].rstrip('，,。；;')
        return text[:19].rstrip() + '…'

    def prompt(self, event: GameEvent) -> str:
        emotion = {EventType.PLAYER_DEATH:'先体谅失败，连续失败时逐渐转为鼓励；不能编造失败次数。', EventType.BOSS_DEFEATED:'只有确认胜利才庆祝。', EventType.BOSS_FIGHT:'保持紧张，最多24个汉字，避免遮挡战斗。', EventType.EXPLORING:'可以偶尔吐槽跑图节奏，也允许沉默。', EventType.PLAYER_HIT:'适当提醒或调侃，不要持续辱骂。'}.get(event.type,'根据可靠证据自然回应，可以保持沉默。')
        return f'{self.style_prompt()} {emotion} 风格权重：{json.dumps(self.config.personality_parameters,ensure_ascii=False)}。'
