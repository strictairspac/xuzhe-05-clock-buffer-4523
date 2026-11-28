import os
import sys
import unittest
from pathlib import Path
from unittest import mock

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

from src.domain.engine import compute
from src.domain.fixtures import SAMPLE
from src.domain.inputs import Payload
from src.encoding import checksum
from src.models import checkpoints, inputs, metadata, results, runs, users
from src.repositories import progress as progress_repo
from src.repositories import runs as runs_repo
from src.services import execution
from src.services.evidence import make_export
from src.services.profile import describe


class WorkerExecutionTest(unittest.TestCase):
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

    def test_worker_retries_and_finishes_resumed_run(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]

        # First worker claims the run, then crashes mid-replay after step 5.
        claimed = runs_repo.claim_next()
        _id, claim, actor, payload, saved = claimed
        self.assertIsNone(saved)
        parsed = Payload.model_validate(payload)

        def crashing_persist(checkpoint):
            if checkpoint.last_index > 5:
                raise RuntimeError("worker vanished")
            return progress_repo.save_checkpoint(run_id, claim, checkpoint.to_dict())

        from src.domain.engine import resume_compute

        with self.assertRaises(RuntimeError):
            resume_compute(parsed, None, crashing_persist)

        # Lease expires and the worker loop runs again: it takes over and
        # resumes from the persisted checkpoint instead of restarting.
        with self.db.begin() as connection:
            connection.execute(runs.update().where(runs.c.id == run_id).values(lease_at_ms=0))
        self.assertTrue(execution.execute_next())

        finished = runs_repo.get_run(run_id)
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["attempts"], 2)
        self.assertEqual(finished["evidence"], self.expected)
        self.assertEqual(finished["checksum"], checksum(self.expected))

        export = make_export(describe(), finished)
        self.assertIn(run_id, export)
        self.assertIn(checksum(self.expected), export)

        with self.db.connect() as connection:
            self.assertIsNone(connection.execute(
                select(checkpoints.c.run_id).where(checkpoints.c.run_id == run_id)
            ).first())
            self.assertEqual(
                connection.execute(select(results.c.evidence).where(
                    results.c.run_id == run_id
                )).scalar_one(),
                self.expected,
            )

    def test_worker_finishes_fresh_run_in_one_attempt(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        self.assertTrue(execution.execute_next())
        self.assertFalse(execution.execute_next())  # queue drained
        finished = runs_repo.get_run(run_id)
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["attempts"], 1)
        self.assertEqual(finished["evidence"], self.expected)

    def test_claim_lost_worker_does_not_fail_or_finish_the_run(self):
        row = runs_repo.enqueue("batch-1", "operator@demo.local")
        run_id = row["id"]
        with mock.patch.object(execution, "resume_compute", side_effect=execution.ClaimLost()):
            self.assertTrue(execution.execute_next())
        current = runs_repo.get_run(run_id)
        self.assertEqual(current["status"], "running")
        self.assertIsNone(current["finished_at_ms"])
        self.assertIsNone(current["error"])
        self.assertEqual(current["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
