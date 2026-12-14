"""주문 주기 작업 — 키트 `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from sandcorp_kit.jobs.registry import JobContext, periodic

from orders import ledger_writes


@periodic(
    "model.proposal_deadline", cron="*/5 * * * *", scope="tenant", missed="run_once", retries=1
)
def proposal_deadline(run: JobContext) -> dict[str, int]:
    """장부에 안 보이는 새 거래처를 시한에 멈춘다(`orders.ledger_writes.expire`)."""
    return {"stopped": ledger_writes.expire()}
