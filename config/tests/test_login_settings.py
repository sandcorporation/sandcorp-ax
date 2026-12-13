"""사람 로그인: `OIDC_POST_LOGOUT_REDIRECT_URI` 가 있으면 로그아웃이 인증 서버까지 간다(#414)."""

import os
import runpy
from typing import Any

import pytest
from django.conf import settings

_LOGIN = {
    "OIDC_ISSUER": "https://auth.example.test",
    "OIDC_CLIENT_ID": "app-example",
    "OIDC_CLIENT_SECRET": "test-only-secret",
}


@pytest.mark.parametrize("address", ["", "https://app.example.test/"])
def test_post_logout_address_is_passed_as_written(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """끝 슬래시까지 인증 서버에 등록한 값과 같아야 한다. 비면 키를 넣지 않는다."""
    for name in [n for n in os.environ if n.startswith("OIDC_")]:
        monkeypatch.delenv(name)
    for name, value in {**_LOGIN, "OIDC_POST_LOGOUT_REDIRECT_URI": address}.items():
        monkeypatch.setenv(name, value)
    loaded: dict[str, Any] = runpy.run_path(str(settings.BASE_DIR / "config" / "settings.py"))
    provider = loaded["SANDCORP_KIT"]["AUTH"]["PROVIDERS"]["sandcorp"]
    assert provider.get("post_logout_redirect_uri", "") == address
    assert ("post_logout_redirect_uri" in provider) == bool(address)
