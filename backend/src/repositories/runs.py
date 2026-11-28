from sqlalchemy import and_, or_, select

from src.constants import Action, LEASE_MS, MAX_ATTEMPTS, Status
from src.database import engine
from src.encoding import checksum, new_id, now_ms
from src.models import checkpoints, inputs, results, runs
from src.repositories.audit import record
from src.repositories.progress import clear_checkpoint, load_checkpoint, reassign_checkpoint


public = [column for column in runs.c if column.name not in {"claim", "lease_at_ms"}]


def enqueue(batch_id: str, actor: str):
    row = {
        "id": new_id(), "input_id": batch_id, "actor": actor,
        "status": Status.QUEUED, "attempts": 0, "created_at_ms": now_ms(),
    }
    with engine.begin() as connection:
        connection.execute(runs.insert().values(**row))
        record(connection, actor, Action.QUEUE, row["id"])
    return row


def claim_next():
    with engine.begin() as connection:
        now = now_ms()
        claimable = or_(
            runs.c.status == Status.QUEUED,
            and_(runs.c.status == Status.RUNNING, runs.c.lease_at_ms <= now),
        )
        query = select(runs).where(claimable).order_by(runs.c.created_at_ms, runs.c.id)
        row = connection.execute(query.limit(1).with_for_update(skip_locked=True)).mappings().first()
        if row is None:
            return None
        if row["attempts"] >= MAX_ATTEMPTS:
            connection.execute(runs.update().where(runs.c.id == row["id"]).values(
                status=Status.FAILED, finished_at_ms=now, claim=None, lease_at_ms=None,
                error="Execution lease expired repeatedly",
            ))
            clear_checkpoint(connection, row["id"])
            record(connection, row["actor"], Action.COMPLETE, row["id"])
            return None
        claim = new_id()
        connection.execute(runs.update().where(runs.c.id == row["id"]).values(
            status=Status.RUNNING, attempts=row["attempts"] + 1, claim=claim, lease_at_ms=now + LEASE_MS,
        ))
        # Fence any process still holding the previous claim before the new
        # attempt writes its first checkpoint.
        reassign_checkpoint(connection, row["id"], claim)
        payload = connection.execute(select(inputs.c.payload).where(inputs.c.id == row["input_id"])).scalar_one()
        # Read inside the same transaction so the resumed attempt sees the
        # progress that was committed under the previous (now superseded) claim.
        saved = load_checkpoint(connection, row["id"])
        return row["id"], claim, row["actor"], payload, saved


def finish(run_id: str, claim: str, actor: str, evidence=None, error=None) -> bool:
    with engine.begin() as connection:
        statement = runs.update().where(
            runs.c.id == run_id, runs.c.claim == claim, runs.c.status == Status.RUNNING,
        ).values(
            status=Status.FAILED if error else Status.SUCCEEDED, finished_at_ms=now_ms(),
            claim=None, lease_at_ms=None, error=error,
        )
        if connection.execute(statement).rowcount != 1:
            return False
        if error is None:
            connection.execute(results.insert().values(
                run_id=run_id, checksum=checksum(evidence), evidence=evidence,
            ))
        clear_checkpoint(connection, run_id)
        record(connection, actor, Action.COMPLETE, run_id)
        return True


def _with_progress(row) -> dict:
    item = dict(row)
    saved = item.pop("checkpoint", None)
    item["progress_step"] = saved["last_index"] if saved else 0
    return item


def get_run(run_id: str):
    query = select(*public, results.c.evidence, results.c.checksum,
                   checkpoints.c.progress.label("checkpoint")).select_from(
        runs.outerjoin(results, runs.c.id == results.c.run_id)
        .outerjoin(checkpoints, runs.c.id == checkpoints.c.run_id)
    ).where(runs.c.id == run_id)
    with engine.connect() as connection:
        row = connection.execute(query).mappings().first()
        return _with_progress(row) if row else None


def list_runs(limit: int, offset: int):
    query = select(*public, checkpoints.c.progress.label("checkpoint")).select_from(
        runs.outerjoin(checkpoints, runs.c.id == checkpoints.c.run_id)
    ).order_by(runs.c.created_at_ms.desc(), runs.c.id.desc())
    with engine.connect() as connection:
        rows = connection.execute(query.limit(limit).offset(offset)).mappings()
        return [_with_progress(row) for row in rows]
