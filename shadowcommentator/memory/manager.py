"""Local SQLite history with explicit simulation and confidence boundaries."""
from collections import deque
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from ..contracts import Comment, EventType, GameEvent


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class MemoryManager:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute('PRAGMA journal_mode=WAL')
        self._db.executescript('''
        CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, started_at TEXT, ended_at TEXT, summary TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, session_id TEXT, type TEXT, scene TEXT,
            boss_id TEXT, confidence REAL, source TEXT, evidence TEXT, occurred_at TEXT, transient_id REAL,
            UNIQUE(session_id,type,transient_id));
        CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY, session_id TEXT, text TEXT, style TEXT, created_at TEXT);
        CREATE INDEX IF NOT EXISTS event_scene ON events(scene,boss_id);
        ''')
        self.session_id = uuid.uuid4().hex
        self._db.execute('INSERT INTO sessions(id,started_at,summary) VALUES(?,?,?)', (self.session_id, utc_now(), ''))
        self._db.commit()
        self.short_term = deque(maxlen=24)
        self._last_state = None
        self._boss_attempt = None

    def record_event(self, event: GameEvent):
        if event.simulated or not event.confirmed or event.confidence < 0.8 or event.type == EventType.UNKNOWN or not event.evidence:
            return False
        with self._lock:
            if event.type == EventType.BOSS_FIGHT:
                if not event.boss_id or self._boss_attempt == event.boss_id:
                    return False
                self._boss_attempt = event.boss_id
            elif event.type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED):
                self._boss_attempt = None
            # State scenes can repeat for hours; persist state transitions, not every inference.
            state = (event.type.value, event.scene, event.boss_id)
            if self._last_state == state:
                return False
            self._last_state = state
            cursor = self._db.execute('INSERT OR IGNORE INTO events(session_id,type,scene,boss_id,confidence,source,evidence,occurred_at,transient_id) VALUES(?,?,?,?,?,?,?,?,?)',
                (self.session_id,event.type.value,event.scene,event.boss_id,event.confidence,'vision-cross-frame' if event.type in (EventType.PLAYER_DEATH,EventType.BOSS_DEFEATED) else 'vision',json.dumps(event.evidence,ensure_ascii=False),utc_now(),event.occurred_at))
            if cursor.rowcount == 0:
                return False
            self.short_term.append(f'{event.type.value}：{event.scene}，证据：{"；".join(event.evidence)}')
            self._db.execute('UPDATE sessions SET summary=? WHERE id=?', ('；'.join(self.short_term)[-1500:],self.session_id))
            self._db.commit()
        return True

    def record_comment(self, comment: Comment):
        if comment.simulated:
            return False
        with self._lock:
            self._db.execute('INSERT INTO comments(session_id,text,style,created_at) VALUES(?,?,?,?)', (self.session_id,comment.text,comment.style,utc_now()))
            self._db.commit()
        return True

    def context(self, scene: str = '', boss_id: str | None = None) -> str:
        with self._lock:
            deaths = self._db.execute('SELECT COUNT(*) FROM events WHERE type=?', (EventType.PLAYER_DEATH.value,)).fetchone()[0]
            rows = self._db.execute('SELECT type,scene,boss_id,evidence FROM events WHERE (?="" OR scene=? OR boss_id=?) ORDER BY id DESC LIMIT 6', (scene,scene,boss_id)).fetchall()
            comments = self._db.execute('SELECT text FROM comments ORDER BY id DESC LIMIT 8').fetchall()
            boss_rows = []
            if boss_id:
                boss_rows = self._db.execute('SELECT type,COUNT(*) FROM events WHERE boss_id=? GROUP BY type', (boss_id,)).fetchall()
        return json.dumps({'confirmed_deaths':deaths,'boss_records':dict(boss_rows),'recent_events':rows,'recent_comments':[r[0] for r in comments]},ensure_ascii=False)[-3000:]

    def reset(self):
        with self._lock:
            self._db.executescript('DELETE FROM events; DELETE FROM comments; DELETE FROM sessions;')
            self.session_id = uuid.uuid4().hex
            self._db.execute('INSERT INTO sessions(id,started_at,summary) VALUES(?,?,?)', (self.session_id,utc_now(),''))
            self._db.commit()
            self.short_term.clear()
            self._last_state = None
            self._boss_attempt = None

    def close(self):
        with self._lock:
            self._db.execute('UPDATE sessions SET ended_at=? WHERE id=?', (utc_now(),self.session_id))
            self._db.commit()
            self._db.close()
