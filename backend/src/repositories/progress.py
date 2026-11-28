from sqlalchemy import select

from src.database import engine
from src.encoding import now_ms
from src.models import checkpoints
from src.repositories.seed import insert_if_missing


def load_checkpoint(connection, run_id: str) -> dict | None:
    row = connection.execute(
        select(checkpoints.c.progress).where(checkpoints.c.run_id == run_id)
    ).first()
    return row[0] if row else None


def reassign_checkpoint(connection, run_id: str, claim: str) -> None:
    """Move any existing checkpoint to a new claim during lease takeover.

    Done inside the claiming transaction so a superseded process is fenced
    even before the new process writes its first checkpoint.
    """
    connection.execute(checkpoints.update().where(
        checkpoints.c.run_id == run_id,
    ).values(claim=claim, updated_at_ms=now_ms()))


def save_checkpoint(run_id: str, claim: str, progress: dict) -> bool:
    """Fenced checkpoint write.

    Returns False when the stored checkpoint belongs to a newer claim, which
    means this process has lost the lease and must not modify progress.
    """
    with engine.begin() as connection:
        existing = connection.execute(
            select(checkpoints.c.claim).where(checkpoints.c.run_id == run_id)
        ).first()
        if existing is None:
            insert_if_missing(connection, checkpoints, {
                "run_id": run_id,
                "claim": claim,
                "progress": progress,
                "updated_at_ms": now_ms(),
            }, "run_id")
            stored = connection.execute(
                select(checkpoints.c.claim).where(checkpoints.c.run_id == run_id)
            ).scalar_one()
            return stored == claim
        if existing[0] != claim:
            return False
        connection.execute(checkpoints.update().where(
            checkpoints.c.run_id == run_id, checkpoints.c.claim == claim,
        ).values(progress=progress, updated_at_ms=now_ms()))
        return True


def clear_checkpoint(connection, run_id: str) -> None:
    connection.execute(checkpoints.delete().where(checkpoints.c.run_id == run_id))
