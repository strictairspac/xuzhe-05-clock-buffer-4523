from sqlalchemy import Engine

from src.domain.clock import Clock
from src.domain.inputs import Payload
from src.domain.replay import run
from src.domain.storage import SliceStore


def compute(payload: Payload, db: Engine) -> dict:
    store = SliceStore(payload.pages)
    buffer = Clock(payload.frames, store)
    evidence, metrics = run(buffer, payload.events)
    return {
        "capacity": payload.frames,
        "metrics": metrics,
        "trace": evidence,
        "buffer": {"hand": buffer.hand, "frames": buffer.snapshot()},
        "handoff": store.statement(),
    }
