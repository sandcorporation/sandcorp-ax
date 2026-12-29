"""intake 주기 작업 — 키트 `kit_jobs` 가 앱마다 `jobs.py` 를 찾아 등록한다."""

from sandcorp_kit.jobs.registry import JobContext, periodic

from intake import mailbox_in, replies, retention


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


# 이름은 DB 에 저장돼 있다 — 바꾸지 않는다.
@periodic("connector.look_unknown", cron="*/10 * * * *", scope="global", missed="skip", retries=1)
def look_unknown(run: JobContext) -> dict[str, int]:
    """알 수 없는 답장을 10분마다 서비스에 묻는다(`intake.replies.look_unknown`, 빌 때까지)."""
    looked = 0
    while n := replies.look_unknown():  # 물은 답장은 `looked_at` 이 지금이라 다음 묶음에서 빠진다
        looked += n
    return {"looked": looked}
