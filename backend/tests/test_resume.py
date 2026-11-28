import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from src.domain.clock import Clock
from src.domain.engine import ClaimLost, compute, resume_compute
from src.domain.fixtures import SAMPLE
from src.domain.inputs import Payload
from src.domain.progress import Checkpoint
from src.domain.replay import apply_event
from src.domain.storage import SliceStore


PAYLOAD = Payload.model_validate(SAMPLE)


def fresh_replay():
    store = SliceStore(PAYLOAD.pages)
    clock = Clock(PAYLOAD.frames, store)
    return clock, store


class ResumeEquivalenceTest(unittest.TestCase):
    def test_every_cut_point_matches_one_shot_run(self):
        expected = compute(PAYLOAD, db=None)
        total = len(PAYLOAD.events)
        for cut in range(0, total + 1):
            with self.subTest(cut=cut):
                clock, store = fresh_replay()
                trace = []
                saved = None
                for position in range(1, cut + 1):
                    event = PAYLOAD.events[position - 1]
                    trace.append({
                        "step": position,
                        **event.model_dump(),
                        **apply_event(clock, event),
                    })
                    saved = Checkpoint(position, trace, clock.capture(), store.capture())

                result = resume_compute(PAYLOAD, saved, lambda _checkpoint: True)
                self.assertEqual(result, expected)

    def test_resume_without_checkpoint_replays_everything(self):
        result = resume_compute(PAYLOAD, None, lambda _checkpoint: True)
        self.assertEqual(result, compute(PAYLOAD, db=None))

    def test_dirty_eviction_is_billed_exactly_once_across_resume(self):
        # Cut immediately after the first miss, where the first slice has
        # already been written dirty and later eviction must not double-bill.
        clock, store = fresh_replay()
        trace = []
        saved = None
        for position in range(1, 4):
            event = PAYLOAD.events[position - 1]
            trace.append({
                "step": position, **event.model_dump(), **apply_event(clock, event),
            })
            saved = Checkpoint(position, trace, clock.capture(), store.capture())

        io_before = len(store.io)
        result = resume_compute(PAYLOAD, saved, lambda _checkpoint: True)
        expected = compute(PAYLOAD, db=None)
        self.assertEqual(result["handoff"], expected["handoff"])
        # I/O recorded before the cut is retained, not replayed.
        self.assertGreater(io_before, 0)
        self.assertEqual(
            result["handoff"]["reads"], expected["handoff"]["reads"],
        )
        self.assertEqual(
            result["handoff"]["writes"], expected["handoff"]["writes"],
        )
        self.assertEqual(
            result["handoff"]["cost_ms"], expected["handoff"]["cost_ms"],
        )

    def test_new_slices_still_load_after_resume(self):
        # Resume from step 0: every not-yet-read slice must still miss and pay
        # its read cost on first access.
        expected = compute(PAYLOAD, db=None)
        result = resume_compute(PAYLOAD, None, lambda _checkpoint: True)
        self.assertEqual(
            result["metrics"]["misses"], expected["metrics"]["misses"],
        )
        self.assertGreater(result["handoff"]["reads"], 0)

    def test_blocked_loads_survive_resume(self):
        payload = Payload.model_validate({
            "frames": 1,
            "pages": [
                {"code": "A", "read_ms": 4, "write_ms": 10},
                {"code": "B", "read_ms": 5, "write_ms": 11},
            ],
            "events": [
                {"op": "read", "code": "A"},
                {"op": "pin", "code": "A"},
                {"op": "read", "code": "B"},  # all_frames_pinned
                {"op": "unpin", "code": "A"},
                {"op": "read", "code": "B"},  # now evicts A and loads B
            ],
        })
        expected = compute(payload, db=None)
        clock = Clock(payload.frames, SliceStore(payload.pages))
        store = clock.store
        trace = []
        for position in range(1, 4):
            event = payload.events[position - 1]
            trace.append({
                "step": position, **event.model_dump(), **apply_event(clock, event),
            })
        saved = Checkpoint(3, trace, clock.capture(), store.capture())
        result = resume_compute(payload, saved, lambda _checkpoint: True)
        self.assertEqual(result, expected)
        self.assertEqual(result["metrics"]["blocked_loads"], 1)

    def test_checkpoint_round_trip_through_dict(self):
        clock, store = fresh_replay()
        trace = []
        for position, event in enumerate(PAYLOAD.events[:5], 1):
            trace.append({
                "step": position, **event.model_dump(), **apply_event(clock, event),
            })
        saved = Checkpoint(5, trace, clock.capture(), store.capture())
        rebuilt = Checkpoint.from_dict(saved.to_dict())
        result = resume_compute(PAYLOAD, rebuilt, lambda _checkpoint: True)
        self.assertEqual(result, compute(PAYLOAD, db=None))

    def test_reject_unknown_checkpoint_version(self):
        bad = {"version": 999, "last_index": 1, "trace": [], "clock": {}, "store": {}}
        with self.assertRaises(Exception):
            Checkpoint.from_dict(bad)

    def test_fence_stops_old_process_before_more_events(self):
        clock, store = fresh_replay()
        trace = []
        for position in range(1, 4):
            event = PAYLOAD.events[position - 1]
            trace.append({
                "step": position, **event.model_dump(), **apply_event(clock, event),
            })
        saved = Checkpoint(3, trace, clock.capture(), store.capture())
        hand_at_cut = clock.hand
        calls = []

        def persist(_checkpoint):
            calls.append(_checkpoint.last_index)
            return False

        with self.assertRaises(ClaimLost):
            resume_compute(PAYLOAD, saved, persist)
        # Fails on the very first post-resume event and applies nothing else.
        self.assertEqual(calls, [4])
        self.assertEqual(clock.hand, hand_at_cut)

    def test_final_result_shape_is_unchanged(self):
        result = compute(PAYLOAD, db=None)
        self.assertEqual(
            set(result), {"capacity", "metrics", "trace", "buffer", "handoff"},
        )
        self.assertEqual(len(result["trace"]), len(PAYLOAD.events))
        self.assertEqual(len(result["buffer"]["frames"]), PAYLOAD.frames)
        self.assertEqual(result["capacity"], PAYLOAD.frames)


if __name__ == "__main__":
    unittest.main()
