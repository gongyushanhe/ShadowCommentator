"""Small offline lexical RAG. Empty by default; no invented Phantom Blade Zero facts."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from pydantic import BaseModel, Field, ConfigDict
from ..contracts import GameEvent


class KnowledgeEntry(BaseModel):
    model_config = ConfigDict(extra='ignore')
    id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=12000)
    source: str = Field(min_length=1, max_length=500)
    source_url: str = Field(default='', max_length=2000)
    confidence: float = Field(ge=0, le=1)
    spoiler_level: int = Field(default=3, ge=0, le=3)
    updated_at: str
    boss_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    demo: bool = False


def tokens(text):
    text = text.lower()
    words = set(re.findall(r'[a-z0-9_]{2,}',text))
    for run in re.findall(r'[\u4e00-\u9fff]+',text):
        words.update(run[i:i+2] for i in range(len(run)-1))
        if len(run) == 1:
            words.add(run)
    return words


class GameKnowledgeBase:
    def __init__(self, path: Path):
        self.path = Path(path)
        if self.path.suffix.lower() != '.json':
            self.path = self.path / 'knowledge.json'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.entries: list[KnowledgeEntry] = []
        if self.path.exists():
            self.entries = [KnowledgeEntry.model_validate(x) for x in json.loads(self.path.read_text(encoding='utf-8-sig'))]

    def import_file(self, path: Path) -> int:
        path = Path(path)
        if path.stat().st_size > 5*1024*1024:
            raise ValueError('知识文件上限 5MB，请拆分资料后导入')
        text = path.read_text(encoding='utf-8-sig')
        if path.suffix.lower() == '.json':
            data = json.loads(text)
            if isinstance(data, dict):
                data = data.get('entries', [data])
            parsed = [KnowledgeEntry.model_validate(x) for x in data]
        elif path.suffix.lower() in ('.md','.markdown','.txt'):
            # Plain documents default to high spoiler risk and unverified source, requiring curation.
            parsed = [KnowledgeEntry(id=hashlib.sha256(text.encode()).hexdigest()[:24],title=path.stem,category='待整理资料',content=text[:12000],source=str(path),source_url='',confidence=0.3,spoiler_level=3,updated_at=datetime.now(timezone.utc).isoformat())]
        else:
            raise ValueError('仅支持 JSON、Markdown、TXT 文件')
        indexed = {entry.id:entry for entry in self.entries}
        indexed.update({entry.id:entry for entry in parsed})
        updated = list(indexed.values())
        temporary = self.path.with_suffix('.json.tmp')
        temporary.write_text(json.dumps([x.model_dump() for x in updated],ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(temporary,self.path)
        self.entries = updated
        return len(parsed)

    def retrieve(self, event: GameEvent, spoilers: bool = False) -> list[KnowledgeEntry]:
        if event.simulated or not event.confirmed or event.confidence < 0.8:
            return []
        query = tokens(event.scene+' '+(event.boss_id or '')+' '+' '.join(event.evidence))
        if not query:
            return []
        scored = []
        for entry in self.entries:
            if entry.demo or entry.confidence < 0.7:
                continue
            if not spoilers and entry.spoiler_level > 0:
                continue
            is_boss = entry.boss_id is not None or 'boss' in entry.category.lower() or '首领' in entry.category
            if is_boss and (not event.boss_id or entry.boss_id != event.boss_id):
                continue
            score = len(query & tokens(entry.title+' '+entry.content+' '+' '.join(entry.tags)))
            if score:
                scored.append((score,entry))
        return [entry for _,entry in sorted(scored,key=lambda x:x[0],reverse=True)[:3]]

    def format_context(self, event: GameEvent, spoilers: bool = False) -> str:
        return '\n'.join(f'[{e.title} | 来源:{e.source} | 置信度:{e.confidence}] {e.content[:700]}' for e in self.retrieve(event,spoilers))
