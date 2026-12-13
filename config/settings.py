"""설정. 운영 값은 모두 환경 변수로 받는다(키 목록은 `.env.example`)."""

from pathlib import Path
from typing import Any

from config import env

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = env.flag("DJANGO_DEBUG")
SECRET_KEY = env.text("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = env.items("DJANGO_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env.items("DJANGO_CSRF_TRUSTED_ORIGINS")
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = int(env.text("SECURE_HSTS_SECONDS", "0"))

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "sandcorp_kit.core",
    "sandcorp_kit.audit",
    "sandcorp_kit.perm",
    "sandcorp_kit.auth",
    "sandcorp_kit.usage",
    "sandcorp_kit.storage",
    "sandcorp_kit.ai",
    "sandcorp_kit.jobs",
    "sandcorp_kit.slack",
    "sandcorp_kit.mailbox",
    "web",
    "accounts",
    "intake",
    "orders",
    "connector",
    "mailgate",
    "slack",
    "proposals",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "sandcorp_kit.auth.middleware.CredentialBoundary",
    # 되살린 화면을 가를 로그인 표시 쿠키(#412) — 세션 바깥.
    "web.login_mark.LoginMarkMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # 화면 요청에 온 키트 JSON 거부(401·403)를 앱의 막힘 화면으로 — 키트 미들웨어 바깥.
    "web.blocked.BlockedPageMiddleware",
    # 연결 도우미의 기계 자격(Bearer) — 보호 경로(`/helper/`)만 읽는다. 테넌트 해석 앞.
    "sandcorp_kit.auth.resource.BearerMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "sandcorp_kit.perm.effective.ScopeMiddleware",
    # 경로 표(`USAGE["HTTP"]["ROUTES"]`)의 요청 수 한도 — 테넌트·인증 미들웨어 뒤.
    "sandcorp_kit.usage.middleware.UsageGuardMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "web.login_mark.context",
            ]
        },
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env.text("DB_NAME", "ax"),
        "USER": env.text("DB_USER", "ax"),
        "PASSWORD": env.text("DB_PASSWORD"),
        "HOST": env.text("DB_HOST", "127.0.0.1"),
        "PORT": env.text("DB_PORT", "5432"),
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "Asia/Seoul"
LANGUAGE_CODE = "ko-kr"

# 메일은 키트 가드를 거친다.
EMAIL_BACKEND = "sandcorp_kit.core.mail.GuardedBackend"

# 낡은 CSRF 값(다른 탭에서 로그아웃·다시 로그인)은 영어 기본 화면 대신 앱 화면으로.
CSRF_FAILURE_VIEW = "web.views.csrf_failed"

# ── 사람 로그인: sandcorp-auth(OIDC) ─────────────────────────────────────────
LOGIN_URL = "/kit/auth/social/sandcorp/start/"
LOGIN_SCOPE = "openid email profile"  # profile: 계정에 채울 이름(#408)
_OIDC_ISSUER = env.text("OIDC_ISSUER")
_OIDC_CLIENT_ID = env.text("OIDC_CLIENT_ID")
_OIDC_CLIENT_SECRET = env.text("OIDC_CLIENT_SECRET")
# 발급자·ID·비밀 중 하나라도 비면 로그인 수단이 없다. `redirect_uri` 가 비면 요청 주소로 만든다.
# 로그아웃 뒤 돌아올 주소를 적으면 로그아웃이 인증 서버의 세션도 끝낸다. 비면 앱 세션만 지운다.
_OIDC_POST_LOGOUT = env.text("OIDC_POST_LOGOUT_REDIRECT_URI")
_LOGIN_PROVIDERS = (
    {
        "sandcorp": {
            "type": "oidc",
            "issuer": _OIDC_ISSUER,
            "client_id": _OIDC_CLIENT_ID,
            "client_secret": _OIDC_CLIENT_SECRET,
            "redirect_uri": env.text("OIDC_REDIRECT_URI"),
            "scope": LOGIN_SCOPE,
            "id_token_alg": env.text("OIDC_ID_TOKEN_ALG", default="EdDSA"),
            **({"post_logout_redirect_uri": _OIDC_POST_LOGOUT} if _OIDC_POST_LOGOUT else {}),
        }
    }
    if _OIDC_ISSUER and _OIDC_CLIENT_ID and _OIDC_CLIENT_SECRET
    else {}
)

# 운영자(테넌트를 만드는 우리 쪽) 메일. 첫 로그인 때 관리 화면 권한을 받는다.
AX_OPERATOR_EMAILS = env.items("AX_OPERATOR_EMAILS")

# 초대 만료(일). 보내거나 다시 보낸 때부터 잰다.
AX_INVITE_DAYS = int(env.text("AX_INVITE_DAYS", "7"))

# 역할별 스코프. owner 는 `*` 고정(키트).
ROLES = {
    "admin": {
        "name": "관리자",
        "scopes": [
            "role.read",
            "role.manage",
            "member.manage",
            "audit.read",
            "intake.*",
            "flow.manage",
            # 월 AI 비용 한도(키트 `set_limit`) — 설정 화면.
            "usage.manage",
            # Slack 연결·채널 목록(키트 `kit_slack`) — 흐름 설정 화면.
            "slack.manage",
            "slack.read",
            # 메일 계정 연결(키트 `kit_mailbox`) — 메일 연결 화면.
            "mailbox.manage",
            "mailbox.read",
            # 새 거래처를 거래처 장부에 넣기(확인함 등록 초안).
            "ledger_customer.write",
        ],
    },
    "staff": {"name": "직원", "scopes": ["intake.*"]},
    # 직원에게 따로 주고 거두는 역할. 관리자·소유자는 자기 역할에 이 스코프가 있어 거둘 수 없다.
    "ledger_writer": {"name": "거래처 장부 쓰기", "scopes": ["ledger_customer.write"]},
    # 연결 도우미 기계 자격(사람 아님). 도우미 끝점만.
    "helper": {"name": "연결 도우미", "scopes": ["helper.run"]},
}

# 연결 도우미 기계 자격을 내는 인증 서버(client_credentials). 비어 있으면 도우미 끝점이 닫힌다.
AX_HELPER_ISSUER = env.text("HELPER_TOKEN_ISSUER")
# 검토 환경 전용: 엑셀 파일에 바로 쓰는 가짜 도우미 명령(`fake_helper`). 운영에서는 비운다.
AX_FAKE_HELPER = env.flag("FAKE_HELPER")
if AX_FAKE_HELPER and not env.flag("KIT_ALLOW_FAKE"):
    # 가짜 어댑터와 같은 문턱 — 검토 환경 표시(KIT_ALLOW_FAKE) 없이는 운영 설정이 뜨지 않는다.
    raise RuntimeError("FAKE_HELPER 는 KIT_ALLOW_FAKE 가 켜진 검토 환경에서만 켠다")
_HELPER_ISSUERS = (
    [
        {
            "iss": AX_HELPER_ISSUER,
            "jwks_uri": env.text("HELPER_JWKS_URI"),
            "audience": env.text("HELPER_AUDIENCE"),
        }
    ]
    if AX_HELPER_ISSUER
    else []
)

# 메일 서비스(인바운드 웹훅·답장 보내기). 지금 구현은 가짜(`fake`, 검토 환경) 하나다 — 비우면
# 웹훅이 닫힌다(404). 가짜는 키트 `ALLOW_FAKE`(`KIT_ALLOW_FAKE`)가 켜진 환경에서만 풀린다.
AX_MAIL_SERVICE = env.text("MAIL_SERVICE")
# 받는 주소 도메인 — 업무 정의를 저장할 때 `<slug>-<무작위 8자>@<이 도메인>` 을 발급한다.
AX_MAIL_INBOUND_DOMAIN = env.text("MAIL_INBOUND_DOMAIN")
# 답장을 보내는 우리 주소(보낸 이 이름은 고객사 이름).
AX_MAIL_FROM = env.text("MAIL_FROM")
# 보낸 이 해시(HMAC) 키. 비우면 `SECRET_KEY` 에서 파생한다.
AX_MAIL_SENDER_HASH_KEY = env.text("MAIL_SENDER_HASH_KEY")
# 웹훅 다음 단계: 인바운드는 받는 주소 → 테넌트 → 거름 → 건(`intake.mail_in`), 반송·수신 거부는
# 답장 상태·막힌 주소(`connector.replies`).
AX_MAIL_HOOKS = {
    "inbound": "intake.mail_in.receive",
    "delivery": "connector.replies.on_delivery",
}
_MAIL_SLOTS = {"mailgate.service": AX_MAIL_SERVICE} if AX_MAIL_SERVICE else {}
_MAIL_ADAPTERS = (
    {
        "mailgate.service": {
            AX_MAIL_SERVICE: {
                "default": {
                    "ID": f"ax-mail-{AX_MAIL_SERVICE}",
                    "OPTIONS": {
                        "API_KEY": env.text("MAIL_API_KEY"),
                        "WEBHOOK_SECRET": env.text("MAIL_WEBHOOK_SECRET"),
                    },
                }
            }
        }
    }
    if AX_MAIL_SERVICE
    else {}
)

_STORAGE_BACKEND = env.text("STORAGE_BACKEND", "local")
_STORAGE_OPTIONS = (
    {
        "BUCKET": env.text("S3_BUCKET"),
        "REGION": env.text("S3_REGION"),
        "ACCESS_KEY_ID": env.text("S3_ACCESS_KEY_ID"),
        "SECRET_ACCESS_KEY": env.text("S3_SECRET_ACCESS_KEY"),
        "ENDPOINT_URL": env.text("S3_ENDPOINT_URL"),
    }
    if _STORAGE_BACKEND == "s3"
    else {"ROOT": env.text("STORAGE_LOCAL_ROOT", str(BASE_DIR / "var" / "storage"))}
)

# Slack 앱(키트 `kit_slack`). 값은 배포 쪽 환경 변수 — 저장소에는 이름만 둔다.
# Slack 앱 쪽 주소: Interactivity `/kit/slack/interactivity/`,
# OAuth Redirect = SLACK_REDIRECT_URI(`/kit/slack/oauth/callback/`),
# Event Subscriptions `/kit/slack/events/`(app_uninstalled·tokens_revoked).
_SLACK_OPTIONS = {
    "CLIENT_ID": env.text("SLACK_CLIENT_ID"),
    "CLIENT_SECRET": env.text("SLACK_CLIENT_SECRET"),
    "API_BASE": env.text("SLACK_API_BASE", "https://slack.com"),
}

# 메일 계정 연결(키트 `kit_mailbox`, Gmail·Outlook OAuth). 값은 배포 쪽 환경 변수.
# 공급자 앱에 주소 둘을 등록한다: MAILBOX_REDIRECT_URI(`/kit/mailbox/oauth/callback/`)와
# MAILBOX_RETURN_URL(`/mailbox/back/` 의 절대 주소 — Microsoft 관리자 동의가 여기로 돌아온다).
_MAILBOX_OPTIONS = {
    "GOOGLE_CLIENT_ID": env.text("GOOGLE_CLIENT_ID"),
    "GOOGLE_CLIENT_SECRET": env.text("GOOGLE_CLIENT_SECRET"),
    "MICROSOFT_CLIENT_ID": env.text("MICROSOFT_CLIENT_ID"),
    "MICROSOFT_CLIENT_SECRET": env.text("MICROSOFT_CLIENT_SECRET"),
}

# AI 후보 모델과 단가(USD/100만 토큰).
_AI_MODEL = env.text("AI_MODEL", "claude-haiku-5-5")
# USD / 100만 토큰
_AI_PRICES = {
    "claude-haiku-5-5": {"input": "0.10", "output": "0.50", "cached": "0.01"},
    "claude-sonnet-5-5": {"input": "2", "output": "10", "cached": "0.10"},
}
# 표에 없는 모형은 가장 비싼 값으로 셈한다 — 비용이 낮게 적히지 않는다.
_AI_PRICE_UNKNOWN = _AI_PRICES["claude-sonnet-5-5"]
# 주문 글 읽기(orders.reading)의 모델 — 따로 고른다.
_AI_READ_MODEL = env.text("AI_READ_MODEL", "claude-haiku-5-5")
_AI_READS = ("orders.read_case", "orders.read_items", "orders.read_once")

# AI 자격: federation 규칙 ID 가 있으면 API 키 대신 로그인 인증 서버의 기계 클라이언트 토큰으로
# 부른다(workload identity federation). 필수 칸이 비면 시작 검사 `kit_ai.E004`.
_AI_FEDERATION_RULE_ID = env.text("AI_FEDERATION_RULE_ID")
# 선택 칸은 비면 넣지 않는다.
_AI_FEDERATION_OPTIONAL = {
    "SERVICE_ACCOUNT_ID": env.text("AI_SERVICE_ACCOUNT_ID"),
    "WORKSPACE_ID": env.text("AI_WORKSPACE_ID"),
}
_AI_IDENTITY = {
    "KIND": "oidc_client_credentials",
    "TOKEN_URL": env.text(
        "AI_IDENTITY_TOKEN_URL", f"{_OIDC_ISSUER.rstrip('/')}/token" if _OIDC_ISSUER else ""
    ),
    "CLIENT_ID": env.text("AI_IDENTITY_CLIENT_ID"),
    "CLIENT_SECRET": env.text("AI_IDENTITY_CLIENT_SECRET"),
    "RESOURCE": env.text("AI_IDENTITY_RESOURCE", "https://api.anthropic.com"),
}
_AI_CREDENTIALS: dict[str, Any] = (
    {
        "FEDERATION": {
            "RULE_ID": _AI_FEDERATION_RULE_ID,
            "ORGANIZATION_ID": env.text("AI_ORGANIZATION_ID"),
            **{key: value for key, value in _AI_FEDERATION_OPTIONAL.items() if value},
            "IDENTITY": _AI_IDENTITY,
        }
    }
    if _AI_FEDERATION_RULE_ID
    else {"API_KEY": env.text("AI_API_KEY")}
)

SANDCORP_KIT: dict[str, Any] = {
    # 고객사마다 테넌트.
    "TENANCY": "multi",
    # 직원 화면은 `/t/<slug>/`, 연결 도우미는 서버가 기계 자격에서 정한다.
    "TENANT_RESOLVERS": [
        "sandcorp_kit.core.tenancy.from_token_claim",
        "accounts.tenancy.from_path",
        "connector.tenancy.from_client",
    ],
    "PERM": {"ROLES": ROLES},
    "AUDIT": {"TRUSTED_PROXIES": env.items("TRUSTED_PROXIES")},
    "AUTH": {
        "MODES": ["session", "resource_server"] if _HELPER_ISSUERS else ["session"],
        "TRUSTED_ISSUERS": _HELPER_ISSUERS,
        "PROTECTED_PATHS": ["/helper/"],
        "KEY_ENCRYPTION_KEY": env.text("KIT_ENCRYPTION_KEY"),
        "LOGIN_URL": LOGIN_URL,
        "PROVIDERS": _LOGIN_PROVIDERS,
        # 확인된 메일에 열린 초대가 있거나 운영자일 때만 가입.
        "ON_FIRST_SOCIAL_LOGIN": "accounts.members.on_first_social_login",
        # 거르지 않는다 — 이어진 계정의 이름을 로그인마다 따라 바꾼다.
        "ALLOW_SOCIAL_LOGIN": "accounts.members.allow_social_login",
    },
    "OUTBOUND": {"ALLOW": env.items("OUTBOUND_ALLOW")},
    # 백업 작업이 상태를 적는 파일과 목적지. 비어 있으면 `kit_check --deploy` 가 실패한다.
    "BACKUP": {
        "STATUS_FILE": env.text("BACKUP_STATUS_FILE"),
        "DESTINATION": env.text("BACKUP_DESTINATION"),
    },
    # 파서가 비운 칸의 후보(orders.ai). 월 한도는 키트 규칙 `ai.monthly.cost`(테넌트별 값).
    "AI": {
        "ROUTES": {
            "orders.fill": [f"anthropic:{_AI_MODEL}"],
            "intake.config_fill": [f"anthropic:{_AI_MODEL}"],
            "intake.map_fill": [f"anthropic:{_AI_MODEL}"],
            "orders.suggest_words": [f"anthropic:{_AI_MODEL}"],
            **{purpose: [f"anthropic:{_AI_READ_MODEL}"] for purpose in _AI_READS},
            # 평가 전용 용도(`manage.py eval_reading`) — 모형마다 하나
            **{f"orders.eval.{m}": [f"anthropic:{m}"] for m in _AI_PRICES},
        },
        # 판 params 에 max_tokens 가 없을 때의 기본.
        # 호출별 한도·생각과의 관계는 orders.ai.ANSWER_TOKENS.
        "MAX_TOKENS": 1024,
    },
    "USAGE": {
        "PRICES": {
            f"anthropic:{m}": _AI_PRICES.get(m, _AI_PRICE_UNKNOWN)
            for m in (_AI_MODEL, _AI_READ_MODEL, *_AI_PRICES)
        }
    },
    # 가짜 어댑터 허용 — 검토 환경만. 운영에서는 비운다.
    "ALLOW_FAKE": env.flag("KIT_ALLOW_FAKE"),
    # 설치가 끝나면 키트 콜백이 이 길로 돌려보낸다(`slack.views.back`).
    "SLACK": {
        "SIGNING_SECRET": env.text("SLACK_SIGNING_SECRET"),
        "REDIRECT_URI": env.text("SLACK_REDIRECT_URI"),
        "RETURN_URL": "/slack/back/",
        # 단추 유효기간(게시 시각 기준). 명세의 「2시간」은 카드 알림 재시도를 버리는 시간이다.
        "STALE_AFTER": "30d",
        "CARD_EXPIRES_AFTER": "2h",  # 못 올린 카드 알림은 버린다(dead 아님)
        "TEXTS": {"NO_ACCOUNT": "AX 계정과 같은 메일의 Slack 계정이 아닙니다"},  # 사람 잇기 거부
    },
    # 공급자에서 돌아오면 키트 콜백이 이 길로 보낸다(`intake.mailbox_link.back`).
    "MAILBOX": {
        "REDIRECT_URI": env.text("MAILBOX_REDIRECT_URI"),
        "RETURN_URL": env.text("MAILBOX_RETURN_URL"),
    },
    "SLOTS": {
        "storage.backend": _STORAGE_BACKEND,
        "slack.api": "http",
        "mailbox.provider": "http",
        **_MAIL_SLOTS,
    },
    "ADAPTERS": {
        "storage.backend": {
            _STORAGE_BACKEND: {
                "default": {"ID": f"ax-{_STORAGE_BACKEND}", "OPTIONS": _STORAGE_OPTIONS}
            }
        },
        "slack.api": {"http": {"default": {"ID": "ax-slack", "OPTIONS": _SLACK_OPTIONS}}},
        "mailbox.provider": {
            "http": {"default": {"ID": "ax-mailbox", "OPTIONS": _MAILBOX_OPTIONS}}
        },
        "ai.provider": {
            "anthropic": {"default": {"ID": "ax-anthropic", "OPTIONS": _AI_CREDENTIALS}}
        },
        **_MAIL_ADAPTERS,
    },
}
