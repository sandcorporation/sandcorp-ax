"""시험 설정. 값은 모두 가짜다."""

import os

from config import env
from config.settings import *

DEBUG = False
SECRET_KEY = "test-only-secret-key-not-used-anywhere-else-0123456789"
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
# 시험에서만 가벼운 해시. 운영 설정이 그대로인지는 web/tests/test_settings.py 가 지킨다.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

TEST_ISSUER = "https://idp.example.test"
AX_HELPER_ISSUER = "https://machines.example.test"
AX_FAKE_HELPER = True
AX_MAIL_SERVICE = "fake"
AX_MAIL_INBOUND_DOMAIN = "in.example.test"
AX_MAIL_FROM = "reply@example.test"
AX_MAIL_CONFIRM_HOSTS = ("mail-settings.example.com",)  # 가짜 전달 확인 링크
HELPER_AUDIENCE = "https://ax.example.test/helper/"

SANDCORP_KIT = {
    **SANDCORP_KIT,
    "TESTING": True,
    "AUTH": {
        **SANDCORP_KIT["AUTH"],
        "KEY_ENCRYPTION_KEY": "test-only-key-encryption-key",
        "MODES": ["session", "resource_server"],
        "TRUSTED_ISSUERS": [
            {
                "iss": AX_HELPER_ISSUER,
                "jwks_uri": f"{AX_HELPER_ISSUER}/jwks",
                "audience": HELPER_AUDIENCE,
            }
        ],
        "PROVIDERS": {
            "sandcorp": {
                "type": "oidc",
                "issuer": TEST_ISSUER,
                "client_id": "test-client",
                "client_secret": "test-only-client-secret",
                "scope": LOGIN_SCOPE,
                "id_token_alg": "EdDSA",
            }
        },
    },
    "OUTBOUND": {"ALLOW": []},
    "SLACK": {
        **SANDCORP_KIT["SLACK"],
        "SIGNING_SECRET": "test-only-slack-signing-secret",
        "REDIRECT_URI": "https://ax.example.test/kit/slack/oauth/callback/",
    },
    "MAILBOX": {
        "REDIRECT_URI": "https://ax.example.test/kit/mailbox/oauth/callback/",
        "RETURN_URL": "https://ax.example.test/mailbox/back/",
    },
    # 저장소 바인딩 없음 → 시험에서는 메모리 fake. Slack·메일·메일함은 가짜 어댑터.
    "SLOTS": {"slack.api": "fake", "mailgate.service": "fake", "mailbox.provider": "fake"},
    "ADAPTERS": {
        "mailgate.service": {
            "fake": {
                "default": {
                    "ID": "ax-mail-fake",
                    "OPTIONS": {"WEBHOOK_SECRET": "test-only-mail-webhook-secret"},
                }
            }
        }
    },
    "AI": {
        **SANDCORP_KIT["AI"],
        "ROUTES": {
            "orders.fill": ["fake:test-model"],
            "intake.config_fill": ["fake:test-model"],
            "intake.map_fill": ["fake:test-model"],
            "orders.suggest_words": ["fake:test-model"],
            "orders.read_case": ["fake:test-model"],
            "orders.read_items": ["fake:test-model"],
            "orders.read_once": ["fake:test-model"],
            "orders.eval.claude-haiku-5-5": ["fake:test-model"],
            "orders.eval.claude-sonnet-5-5": ["fake:test-model"],
        },
    },
    "USAGE": {"PRICES": {"fake:test-model": {"input": "1", "output": "1", "cached": "1"}}},
}

# 시험의 live_server 가 문자열 값을 요구한다.
STATIC_URL = "/static/"

# 변수 없이 친 pytest 도 `make db` 의 DB 에 붙는다(Makefile 과 같은 값). 환경 변수가 이긴다.
globals()["DATABASES"]["default"].update(
    PORT=env.text("DB_PORT") or os.environ.get("DEV_DB_PORT") or "45432",
    PASSWORD=env.text("DB_PASSWORD", "local-only"),
)

# CI 가 마이그레이션 적용본을 되살려 둔 템플릿 DB 이름. 있으면 시험 DB 를 그것에서 복제한다.
if template := os.environ.get("TEST_DB_TEMPLATE"):
    globals()["DATABASES"]["default"]["TEST"] = {"TEMPLATE": template}
AX_OPERATOR_EMAILS = ["ops@example.test"]  # 시험 운영자
