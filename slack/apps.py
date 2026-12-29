from django.apps import AppConfig


class SlackConfig(AppConfig):
    name = "slack"
    label = "ax_slack"
    verbose_name = "Slack 알림"

    def ready(self) -> None:
        from intake import card_hooks, slack_link
        from slack import cards
        from slack.link import ChannelRows, KitSlack

        slack_link.use(KitSlack())
        slack_link.use_store(ChannelRows())
        cards.register()
        card_hooks.on_card_change(cards.refresh)
        card_hooks.on_case_ready(cards.post_case)
        card_hooks.on_case_purged(cards.scrub)
        card_hooks.on_ai_limit(cards.post_limit)
