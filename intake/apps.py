from django.apps import AppConfig


class IntakeConfig(AppConfig):
    name = "intake"
    verbose_name = "확인할 건"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox

        from accounts import mailing, screens
        from connector import jobs as connector_jobs
        from connector import snapshots
        from intake import ai, config_flow, flows, map_ai, replies, report, writes  # noqa: F401 — 문서 렌더러 적재(키트 등록부가 닫히기 전)

        outbox.register(ai.TOPIC, ai.SuggestHandler())
        outbox.register(replies.TOPIC, replies.ReplyHandler())
        outbox.register(map_ai.TOPIC, map_ai.SuggestHandler())

        from sandcorp_kit.mailbox.models import MailConnection
        from sandcorp_kit.mailbox.signals import connection_invalidated

        from intake import mailbox_alert
        from intake.screens import IntakeScreens

        outbox.register(ai.LIMIT_MAIL_TOPIC, mailing.Queued(ai.limit_mail_undelivered))
        outbox.register(mailbox_alert.MAIL_TOPIC, mailing.Queued(mailbox_alert.mail_undelivered))

        connection_invalidated.connect(
            mailbox_alert.on_invalidated, sender=MailConnection, dispatch_uid="ax.mailbox.alert"
        )

        screens.use(IntakeScreens())

        # 도우미 연결(connector)이 부르는 intake 의 일
        connector_jobs.on_write_report(writes.follow)
        snapshots.on_row_check(flows.row_problem)
        snapshots.on_copy(flows.copied)
