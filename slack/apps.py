from django.apps import AppConfig


class SlackConfig(AppConfig):
    name = "slack"
    label = "ax_slack"
    verbose_name = "Slack 알림"

    def ready(self) -> None:
        from intake import slack_link
        from slack.link import KitSlack

        slack_link.use(KitSlack())
