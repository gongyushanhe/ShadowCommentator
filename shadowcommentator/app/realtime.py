"""Latest-frame event scheduling; inference concurrency stays owned by Runtime."""
import time
import threading


class RealtimeScheduler:
    def __init__(self):
        self.latest = None
        self.evidence_at = None
        self.triggered = False
        self.last_started = float('-inf')
        self.dropped = 0
        self.last_reason = '等待有效画面'
        self._lock = threading.RLock()

    def offer(self, frame, signal):
        with self._lock:
            self._offer(frame,signal)

    def _offer(self, frame, signal):
        if self.latest is not None:
            self.dropped += 1
        self.latest = frame
        if signal.get('triggered', signal.get('trigger',False)):
            self.triggered = True
            if self.evidence_at is None:
                self.evidence_at = signal.get('evidence_at', frame.captured_at)
        self.last_reason = signal.get('reason','画面变化较小')

    def take(self, *, busy, allowed, periodic_interval, minimum_interval, now=None):
        with self._lock:
            return self._take(busy=busy,allowed=allowed,periodic_interval=periodic_interval,minimum_interval=minimum_interval,now=now)

    def _take(self, *, busy, allowed, periodic_interval, minimum_interval, now=None):
        now = time.monotonic() if now is None else now
        if busy or not allowed or self.latest is None:
            return None
        elapsed = now-self.last_started
        if elapsed < minimum_interval or (not self.triggered and elapsed < periodic_interval):
            return None
        frame, evidence = self.latest, self.evidence_at
        self.latest = None
        self.evidence_at = None
        self.triggered = False
        self.last_started = now
        return frame, evidence or frame.captured_at

    def clear(self, *, reset_timing=False):
        with self._lock:
            self.latest = None
            self.evidence_at = None
            self.triggered = False
            if reset_timing:
                self.last_started=float('-inf')
