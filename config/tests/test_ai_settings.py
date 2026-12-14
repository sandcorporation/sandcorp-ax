"""AI 자격: `AI_FEDERATION_RULE_ID` 가 있으면 workload identity federation, 없으면 API 키."""

import os
import runpy
from typing import Any

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.test import override_settings

_REQUIRED = {
    "AI_FEDERATION_RULE_ID": "rule-example",
    "AI_ORGANIZATION_ID": "org-example",
    "AI_IDENTITY_CLIENT_ID": "machine-example",
    "AI_IDENTITY_CLIENT_SECRET": "test-only-secret",
    "OIDC_ISSUER": "https://auth.example.test/",
}


def _kit(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> dict[str, Any]:
    for name in [n for n in os.environ if n.startswith(("AI_", "OIDC_"))]:
        monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    kit: dict[str, Any] = runpy.run_path(str(settings.BASE_DIR / "config" / "settings.py"))[
        "SANDCORP_KIT"
    ]
    return kit


def _options(kit: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = kit["ADAPTERS"]["ai.provider"]["anthropic"]["default"]["OPTIONS"]
    return options


def _rejected(kit: dict[str, Any]) -> bool:
    with override_settings(SANDCORP_KIT=kit):
        return any(found.id == "kit_ai.E004" for found in run_checks())


def test_api_key_without_a_federation_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    kit = _kit(monkeypatch, {"AI_API_KEY": "test-only-key", "AI_ORGANIZATION_ID": "org-example"})
    assert _options(kit) == {"API_KEY": "test-only-key"}
    assert not _rejected(kit)


def test_federation_replaces_the_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """선택 칸은 비면 넣지 않고, 신원 token endpoint·resource 는 기본값을 쓴다."""
    kit = _kit(monkeypatch, {**_REQUIRED, "AI_API_KEY": "test-only-key"})
    assert _options(kit) == {
        "FEDERATION": {
            "RULE_ID": "rule-example",
            "ORGANIZATION_ID": "org-example",
            "IDENTITY": {
                "KIND": "oidc_client_credentials",
                "TOKEN_URL": "https://auth.example.test/token",
                "CLIENT_ID": "machine-example",
                "CLIENT_SECRET": "test-only-secret",
                "RESOURCE": "https://api.anthropic.com",
            },
        }
    }
    assert not _rejected(kit)


def test_federation_optional_values(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        **_REQUIRED,
        "AI_SERVICE_ACCOUNT_ID": "account-example",
        "AI_WORKSPACE_ID": "workspace-example",
        "AI_IDENTITY_TOKEN_URL": "https://id.example.test/oauth/token",
        "AI_IDENTITY_RESOURCE": "https://resource.example.test",
    }
    federation = _options(_kit(monkeypatch, env))["FEDERATION"]
    assert federation["SERVICE_ACCOUNT_ID"] == "account-example"
    assert federation["WORKSPACE_ID"] == "workspace-example"
    assert federation["IDENTITY"]["TOKEN_URL"] == "https://id.example.test/oauth/token"
    assert federation["IDENTITY"]["RESOURCE"] == "https://resource.example.test"


@pytest.mark.parametrize(
    "missing",
    ["AI_ORGANIZATION_ID", "AI_IDENTITY_CLIENT_ID", "AI_IDENTITY_CLIENT_SECRET", "OIDC_ISSUER"],
)
def test_kit_check_rejects_federation_missing_a_required_value(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """`OIDC_ISSUER` 도 `AI_IDENTITY_TOKEN_URL` 도 없으면 신원 token endpoint 가 없다."""
    env = {name: value for name, value in _REQUIRED.items() if name != missing}
    assert _rejected(_kit(monkeypatch, env))


def test_reading_defaults_to_sonnet_and_the_rest_to_haiku(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`.env.example` 처럼 빈 값이면 기본 모델이고, `AI_READ_MODEL` 을 주면 읽기만 바뀐다."""
    reads = {"orders.read_case", "orders.read_items", "orders.read_once"}
    rest = {"intake.config_fill", "intake.map_fill", "orders.suggest_words"}
    kit = _kit(monkeypatch, {"AI_READ_MODEL": ""})
    routes = kit["AI"]["ROUTES"]
    assert {routes[p][0] for p in reads} == {"anthropic:claude-sonnet-5-5"}
    assert {routes[p][0] for p in rest} == {"anthropic:claude-haiku-5-5"}
    prices = kit["USAGE"]["PRICES"]
    haiku, sonnet = (prices[f"anthropic:claude-{m}-5-5"] for m in ("haiku", "sonnet"))
    assert (haiku["input"], haiku["output"]) == ("0.10", "0.50")
    assert (sonnet["input"], sonnet["output"]) == ("2", "10")

    routes = _kit(monkeypatch, {"AI_READ_MODEL": "claude-haiku-5-5"})["AI"]["ROUTES"]
    assert {routes[p][0] for p in reads} == {"anthropic:claude-haiku-5-5"}
