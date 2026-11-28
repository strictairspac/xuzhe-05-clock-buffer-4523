from collections import Counter

from src.domain.clock import Clock
from src.domain.inputs import Event, FlushEvent


def apply_event(clock: Clock, event: Event) -> dict:
    if isinstance(event, FlushEvent):
        return clock.flush()
    if event.op == "unpin":
        frame = clock.find(event.code)
        if frame is None or frame.pins == 0:
            return {"status": "no_active_pin"}
        frame.pins -= 1
        return {"status": "unpinned", "pins": frame.pins}
    frame, outcome = clock.access(event.code)
    if frame is None:
        return outcome
    if event.op == "pin":
        frame.pins += 1
    if event.op == "write":
        frame.generation += 1
        frame.dirty = True
    return {**outcome, "generation": frame.generation, "pins": frame.pins}


def metrics_from_trace(evidence: list[dict]) -> dict:
    statuses = Counter(item["status"] for item in evidence)
    accesses = statuses["hit"] + statuses["miss"]
    return {
        "hits": statuses["hit"],
        "misses": statuses["miss"],
        "blocked_loads": statuses["all_frames_pinned"],
        "invalid_unpins": statuses["no_active_pin"],
        "hit_rate": round(statuses["hit"] / accesses, 4) if accesses else 0.0,
    }


def run(clock: Clock, events: list[Event]) -> tuple[list[dict], dict]:
    evidence = [
        {"step": position, **event.model_dump(), **apply_event(clock, event)}
        for position, event in enumerate(events, 1)
    ]
    return evidence, metrics_from_trace(evidence)
