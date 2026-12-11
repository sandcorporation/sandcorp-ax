"""운영 전송기 — 나가는 HTTPS 하나. 도우미는 Django·키트 밖이라 표준 라이브러리를 쓴다."""

from __future__ import annotations

import urllib.error
import urllib.request


def urllib_transport(
    method: str, url: str, body: bytes, headers: dict[str, str]
) -> tuple[int, bytes]:  # pragma: no cover — 바깥 네트워크
    if not url.startswith("https://"):
        raise ValueError("HTTPS 만 쓴다")
    request = urllib.request.Request(url, data=body or None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
