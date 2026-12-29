from django.apps import AppConfig


class ProposalsConfig(AppConfig):
    name = "proposals"
    verbose_name = "거래처 제안"

    def ready(self) -> None:
        from intake import retention
        from proposals import retention as proposal_retention

        retention.on_purge_proposals(proposal_retention.purge)
