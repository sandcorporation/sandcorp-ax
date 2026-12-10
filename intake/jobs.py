"""intake 주기 작업 — 키트 `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from sandcorp_kit.jobs.registry import JobContext, periodic

from intake import retention


@periodic("intake.mail_retention", cron="30 3 * * *", scope="tenant", missed="run_once")
def mail_retention(run: JobContext) -> dict[str, int]:
    """받은 메일·보낸 답장 보관 기한 지우기(`intake.retention`)."""
    return retention.purge().as_dict()
