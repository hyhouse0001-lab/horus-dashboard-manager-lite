"""Transport-independent recovery policy; does not perform network I/O."""
from dataclasses import dataclass
import time

@dataclass
class Session:
    failures: int = 0
    retry_at: float = 0
    last_video: float | None = None
    generation: int = 0
    starting: bool = False

class SessionPolicy:
    def __init__(self, clock=time.monotonic, stagger=2.0):
        self.clock = clock
        self.stagger = stagger
        self.sessions = {}
        self.next_start = 0.0
        self.cloud_retry_at = 0.0

    def begin(self, camera):
        now = self.clock()
        s = self.sessions.setdefault(camera, Session())
        if s.starting or now < max(s.retry_at, self.next_start, self.cloud_retry_at):
            return None
        s.generation += 1
        s.starting = True
        s.last_video = None
        self.next_start = now + self.stagger
        return s.generation

    def video(self, camera, generation):
        s = self.sessions[camera]
        if generation != s.generation:
            return False
        s.last_video = self.clock()
        s.failures = 0
        s.starting = False
        return True

    def fail(self, camera, generation, throttled=False):
        s = self.sessions[camera]
        if generation != s.generation:
            return False
        now = self.clock()
        s.failures += 1
        s.starting = False
        s.last_video = None
        s.generation += 1
        s.retry_at = now + min(120, 5 * 2 ** min(s.failures - 1, 5))
        if throttled:
            self.cloud_retry_at = max(self.cloud_retry_at, now + 60)
        return True

    def live(self, camera, max_age=5):
        s = self.sessions.get(camera)
        return bool(s and s.last_video is not None and self.clock() - s.last_video <= max_age)
