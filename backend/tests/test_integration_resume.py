import os
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

os.environ.setdefault("COMPOSE_PROJECT_NAME", "test-project")
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0001")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DEMO_PASSWORD", "demo-pass-2026")
os.environ.setdefault("DB_DRIVER", "postgresql+psycopg")
os.environ.setdefault("DB_USER", "u")
os.environ.setdefault("DB_PASSWORD", "p")
os.environ.setdefault("DB_NAME", "test")

from sqlalchemy import create_engine, select

from src.domain.engine import compute, resume_compute
from src.domain.fixtures import SAMPLE
from src.domain.inputs import Payload
from src.domain.progress import Checkpoint
from src.encoding import checksum
from src.models import checkpoints, inputs, metadata, results, runs, users
from src.repositories import progress as progress_repo
from src.repositories import runs as runs_repo
from src.services.evidence import make_export
from src.services.profile import describe


class ResumeIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.db = create_engine("sqlite:///:memory:")
        metadata.create_all(self.db)
        runs_repo.engine = self.db
        progress_repo.engine = self.db
        self.payload = Payload.model_validate(SAMPLE).model_dump(mode="json")
        with self.db.begin() as connection:
            connection.execute(users.insert().values(
                email="operator@demo.local", role="operator", password_hash="x",
            ))
            connection.execute(inputs.insert().values(
                id="batch-1", label="t", owner="operator@demo.local",
                checksum=checksum(self.payload), payload=self.payload,
                is_demo=False, created_at_ms=1,
            ))
        self.expected = compute(Payload.model_validate(self.payload), db=None)

    def _cut_after(self, run_id, claim, cut):
        """Run part of the replay and stop, exactly like a crashed worker."""
        parsed = Payload.model_validate(self.payload)

        def persist(checkpoint: Checkpoint) -> bool:
            if checkpoint.last_index > cut:
                raise RuntimeError("simulated worker crash")
            return progress_repo.save_checkpoint(run_id, claim, checkpoint.to_dict())

        with self.assertRaises(RuntimeError):
            resume_compute(parsed, None, persist)

    def test_crash_and_resume_produces_identical_evidence(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]

        claimed = runs_repo.claim_next()
        _id, claim1, actor, payload, saved = claimed
        self.assertIsNone(saved)
        self._cut_after(run_id, claim1, cut=5)

        # Lease expires; a brand-new worker process takes over.
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(lease_at_ms=0))

        claimed2 = runs_repo.claim_next()
        _id, claim2, _actor, _payload, saved2 = claimed2
        self.assertNotEqual(claim1, claim2)
        checkpoint = Checkpoint.from_dict(saved2)
        self.assertEqual(checkpoint.last_index, 5)
        self.assertEqual(len(checkpoint.trace), 5)

        parsed = Payload.model_validate(payload)
        evidence = resume_compute(
            parsed, checkpoint,
            lambda progress: progress_repo.save_checkpoint(run_id, claim2, progress.to_dict()),
        )
        self.assertEqual(evidence, self.expected)
        self.assertTrue(runs_repo.finish(run_id, claim2, actor, evidence=evidence))

        finished = runs_repo.get_run(run_id)
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["evidence"], self.expected)
        self.assertEqual(finished["checksum"], checksum(self.expected))
        self.assertEqual(finished["progress_step"], 0)
        with self.db.connect() as connection:
            self.assertIsNone(connection.execute(
                select(checkpoints.c.run_id).where(checkpoints.c.run_id == run_id)
            ).first())
            stored = connection.execute(
                select(results.c.evidence).where(results.c.run_id == run_id)
            ).scalar_one()
        self.assertEqual(stored, self.expected)

        export = make_export(describe(), finished)
        self.assertIn(checksum(self.expected), export)

    def test_io_charges_are_not_duplicated_after_resume(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        _id, claim1, actor, _payload, _saved = runs_repo.claim_next()
        self._cut_after(run_id, claim1, cut=3)
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(lease_at_ms=0))
        _id, claim2, _actor, payload, saved = runs_repo.claim_next()

        evidence = resume_compute(
            Payload.model_validate(payload), Checkpoint.from_dict(saved),
            lambda progress: progress_repo.save_checkpoint(run_id, claim2, progress.to_dict()),
        )
        self.assertEqual(evidence["handoff"], self.expected["handoff"])
        self.assertEqual(
            evidence["handoff"]["cost_ms"], self.expected["handoff"]["cost_ms"],
        )
        runs_repo.finish(run_id, claim2, actor, evidence=evidence)

    def test_old_claim_cannot_modify_progress_after_takeover(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        _id, claim1, actor, _payload, _saved = runs_repo.claim_next()
        self._cut_after(run_id, claim1, cut=4)
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(lease_at_ms=0))
        _id, claim2, _actor, _payload, saved = runs_repo.claim_next()
        self.assertEqual(Checkpoint.from_dict(saved).last_index, 4)

        # The old process is still alive: every fenced write must be rejected.
        stale = Checkpoint(99, [], {"hand": 0, "frames": []}, {"durable": {}, "io": []}).to_dict()
        self.assertFalse(progress_repo.save_checkpoint(run_id, claim1, stale))
        self.assertFalse(runs_repo.finish(run_id, claim1, actor, evidence={"bogus": True}))

        with self.db.connect() as connection:
            stored = connection.execute(
                select(checkpoints.c.claim, checkpoints.c.progress).where(
                    checkpoints.c.run_id == run_id
                )
            ).one()
        self.assertEqual(stored[0], claim2)
        self.assertEqual(stored[1]["last_index"], 4)
        current = runs_repo.get_run(run_id)
        self.assertEqual(current["status"], "running")
        self.assertIsNone(current["evidence"])
        self.assertEqual(current["progress_step"], 4)

    def test_repeated_lease_expiry_fails_and_clears_checkpoint(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        _id, claim1, actor, _payload, _saved = runs_repo.claim_next()
        self._cut_after(run_id, claim1, cut=2)
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(
                lease_at_ms=0, attempts=3,
            ))
        self.assertIsNone(runs_repo.claim_next())
        failed = runs_repo.get_run(run_id)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["progress_step"], 0)
        with self.db.connect() as connection:
            self.assertIsNone(connection.execute(
                select(checkpoints.c.run_id).where(checkpoints.c.run_id == run_id)
            ).first())

    def test_progress_step_visible_while_running_and_zero_after_finish(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        _id, claim1, actor, _payload, _saved = runs_repo.claim_next()
        self._cut_after(run_id, claim1, cut=6)
        listed = runs_repo.list_runs(10, 0)[0]
        self.assertEqual(listed["id"], run_id)
        self.assertEqual(listed["progress_step"], 6)
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(lease_at_ms=0))
        _id, claim2, _actor, payload, saved = runs_repo.claim_next()
        evidence = resume_compute(
            Payload.model_validate(payload), Checkpoint.from_dict(saved),
            lambda progress: progress_repo.save_checkpoint(run_id, claim2, progress.to_dict()),
        )
        runs_repo.finish(run_id, claim2, actor, evidence=evidence)
        self.assertEqual(runs_repo.list_runs(10, 0)[0]["progress_step"], 0)


if __name__ == "__main__":
    unittest.main()
