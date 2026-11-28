"""Persistent replay progress.

A checkpoint captures everything required to continue a replay after the
worker disappears: how many events were applied, the evidence produced so
far, the CLOCK buffer (hand and frames) and the simulated disk (durable
generations plus every I/O charge already billed).
"""

STATE_VERSION = 1


class CheckpointError(ValueError):
    """Raised when persisted progress cannot be understood by this build."""


class Checkpoint:
    def __init__(self, last_index: int, trace: list[dict], clock: dict, store: dict):
        self.last_index = last_index
        self.trace = trace
        self.clock = clock
        self.store = store

    def to_dict(self) -> dict:
        return {
            "version": STATE_VERSION,
            "last_index": self.last_index,
            "trace": self.trace,
            "clock": self.clock,
            "store": self.store,
        }

    @classmethod
    def from_dict(cls, saved: dict) -> "Checkpoint":
        if not isinstance(saved, dict) or saved.get("version") != STATE_VERSION:
            raise CheckpointError("未知的回放断点版本")
        try:
            last_index = int(saved["last_index"])
            trace = list(saved["trace"])
            clock = dict(saved["clock"])
            store = dict(saved["store"])
        except (KeyError, TypeError, ValueError) as error:
            raise CheckpointError("回放断点内容不完整") from error
        if last_index < 0 or last_index != len(trace):
            raise CheckpointError("回放断点步数与证据不一致")
        return cls(last_index, trace, clock, store)
