from collections.abc import Callable

from sqlalchemy import Engine

from src.domain.clock import Clock
from src.domain.inputs import Payload
from src.domain.progress import Checkpoint
from src.domain.replay import apply_event, metrics_from_trace, run
from src.domain.storage import SliceStore


def build_result(clock: Clock, store: SliceStore, trace: list[dict]) -> dict:
    return {
        "capacity": len(clock.frames),
        "metrics": metrics_from_trace(trace),
        "trace": trace,
        "buffer": {"hand": clock.hand, "frames": clock.snapshot()},
        "handoff": store.statement(),
    }


def compute(payload: Payload, db: Engine) -> dict:
    """One-shot replay, retained as the reference implementation."""
    store = SliceStore(payload.pages)
    buffer = Clock(payload.frames, store)
    evidence, _metrics = run(buffer, payload.events)
    return build_result(buffer, store, evidence)


def restore_replay(payload: Payload, saved: Checkpoint) -> tuple[Clock, SliceStore, list[dict]]:
    """Rebuild buffer, simulated disk and partial evidence from a checkpoint."""
    if saved.last_index > len(payload.events):
        raise CheckpointError("回放断点超出输入轨迹长度")
    store = SliceStore.restore(payload.pages, saved.store)
    clock = Clock.restore(saved.clock, store)
    if len(clock.frames) != payload.frames:
        raise CheckpointError("回放断点帧容量与输入不一致")
    return clock, store, [dict(item) for item in saved.trace]


def resume_compute(
    payload: Payload,
    saved: Checkpoint | None,
    persist: Callable[[Checkpoint], bool],
) -> dict:
    """Drive a replay to completion, persisting progress after every event.

    ``persist`` is a fencing callback: it returns False once the execution
    claim has moved to another process, in which case this process stops
    immediately and must not touch any further progress.
    """
    if saved is None:
        store = SliceStore(payload.pages)
        clock = Clock(payload.frames, store)
        trace: list[dict] = []
        last_index = 0
    else:
        clock, store, trace = restore_replay(payload, saved)
        last_index = saved.last_index

    for position in range(last_index + 1, len(payload.events) + 1):
        event = payload.events[position - 1]
        trace.append({"step": position, **event.model_dump(), **apply_event(clock, event)})
        checkpoint = Checkpoint(
            last_index=position,
            trace=trace,
            clock=clock.capture(),
            store=store.capture(),
        )
        if not persist(checkpoint):
            raise ClaimLost()

    return build_result(clock, store, trace)


class ClaimLost(RuntimeError):
    """The execution lease was taken over; this process must stand down."""
