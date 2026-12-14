"""intake 주기 작업 — 키트 `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from sandcorp_kit.jobs.registry import JobContext, periodic

from intake import mailbox_in, retention


@periodic("intake.mail_retention", cron="30 3 * * *", scope="tenant", missed="run_once", retries=1)
def mail_retention(run: JobContext) -> dict[str, int]:
    """받은 메일·보낸 답장 보관 기한 지우기(`intake.retention`)."""
    return retention.purge().as_dict()


@periodic(
    "intake.mailbox_poll", cron="*/2 * * * *", scope="tenant", missed="skip", timeout=110, retries=1
)
def mailbox_poll(run: JobContext) -> dict[str, int]:
    """연결 메일함(Outlook) 받기 — 2분마다(`intake.mailbox_in`)."""
    return mailbox_in.poll().as_dict()
