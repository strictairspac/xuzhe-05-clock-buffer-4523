import logging

from src.domain.engine import ClaimLost, resume_compute
from src.domain.inputs import Payload
from src.domain.progress import Checkpoint, CheckpointError
from src.encoding import canonical
from src.repositories.progress import save_checkpoint
from src.repositories.runs import claim_next, finish


logger = logging.getLogger(__name__)


def execute_next() -> bool:
    claimed = claim_next()
    if claimed is None:
        return False
    run_id, claim, actor, payload, saved = claimed
    try:
        checkpoint = Checkpoint.from_dict(saved) if saved else None
        parsed = Payload.model_validate(payload)

        def persist(progress: Checkpoint) -> bool:
            return save_checkpoint(run_id, claim, progress.to_dict())

        evidence = resume_compute(parsed, checkpoint, persist)
        canonical(evidence)
    except ClaimLost:
        # Another worker owns the lease now; leave the persisted progress alone.
        logger.warning("Standing down from run %s after losing the claim", run_id)
    except CheckpointError:
        logger.exception("Resumable progress for run %s is unreadable", run_id)
        finish(run_id, claim, actor, error="Resumable progress is unreadable. See worker logs.")
    except Exception:
        logger.exception("Domain calculation failed for run %s", run_id)
        finish(run_id, claim, actor, error="Business calculation failed. See worker logs.")
    else:
        if not finish(run_id, claim, actor, evidence=evidence):
            logger.warning("Ignoring result for expired claim on %s", run_id)
    return True
