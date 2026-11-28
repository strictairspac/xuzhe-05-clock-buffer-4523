from dataclasses import asdict, dataclass

from src.domain.storage import SliceStore


@dataclass
class Frame:
    code: str
    generation: int
    referenced: bool = True
    pins: int = 0
    dirty: bool = False


class Clock:
    def __init__(self, capacity: int, store: SliceStore):
        self.frames: list[Frame | None] = [None] * capacity
        self.hand = 0
        self.store = store

    def find(self, code: str) -> Frame | None:
        return next((frame for frame in self.frames if frame and frame.code == code), None)

    def _choose(self) -> tuple[int | None, list[dict]]:
        visits = []
        for _ in range(2 * len(self.frames)):
            index = self.hand
            frame = self.frames[index]
            self.hand = (index + 1) % len(self.frames)
            if frame is None:
                visits.append({"slot": index, "decision": "empty"})
                return index, visits
            if frame.pins:
                visits.append({"slot": index, "code": frame.code, "decision": "pinned"})
            elif frame.referenced:
                frame.referenced = False
                visits.append({"slot": index, "code": frame.code, "decision": "second_chance"})
            else:
                visits.append({"slot": index, "code": frame.code, "decision": "evict"})
                return index, visits
            if len(visits) == len(self.frames) and all(visit["decision"] == "pinned" for visit in visits):
                break
        return None, visits

    def access(self, code: str) -> tuple[Frame | None, dict]:
        frame = self.find(code)
        if frame:
            frame.referenced = True
            return frame, {"status": "hit"}
        index, visits = self._choose()
        if index is None:
            return None, {"status": "all_frames_pinned", "visits": visits}
        victim = self.frames[index]
        if victim and victim.dirty:
            self.store.persist(victim.code, victim.generation, "eviction")
        frame = Frame(code, self.store.load(code))
        self.frames[index] = frame
        return frame, {"status": "miss", "victim": victim.code if victim else None, "visits": visits}

    def flush(self) -> dict:
        flushed, deferred = [], []
        for frame in self.frames:
            if frame is None or not frame.dirty:
                continue
            if frame.pins:
                deferred.append(frame.code)
            else:
                self.store.persist(frame.code, frame.generation, "flush")
                frame.dirty = False
                flushed.append(frame.code)
        return {"status": "flushed", "flushed": flushed, "deferred": deferred}

    def snapshot(self) -> list[dict]:
        return [
            {"slot": index, "frame": asdict(frame) if frame else None}
            for index, frame in enumerate(self.frames)
        ]

    def capture(self) -> dict:
        """Clock hand and every resident frame, enough to rebuild the buffer."""
        return {"hand": self.hand, "frames": [asdict(frame) if frame else None for frame in self.frames]}

    @classmethod
    def restore(cls, saved: dict, store: SliceStore) -> "Clock":
        clock = cls(len(saved["frames"]), store)
        clock.hand = saved["hand"]
        clock.frames = [Frame(**frame) if frame else None for frame in saved["frames"]]
        return clock
