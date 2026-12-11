"""서버와 이야기하기: 기계 자격 토큰(client_credentials, 메모리에만), 요청마다 판 번호."""

from __future__ import annotations

import gzip
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode

from axhelper import __version__

# (메서드, 주소, 본문, 머리) → (상태, 본문). 운영은 `axhelper.transport.urllib_transport`.
Transport = Callable[[str, str, bytes, dict[str, str]], tuple[int, bytes]]


class Poster(Protocol):
    def get(self, path: str) -> Any: ...

    def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any: ...


class ServerError(Exception):
    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(f"{status}: {body[:200]!r}")
        self.status = status
        self.reason = f"{status}: {body[:200].decode(errors='replace')}"


@dataclass
class Server:
    base: str  # 예: https://ax.example.com/helper/
    token_url: str
    client_id: str
    secret: str
    transport: Transport
    _token: str = ""
    _until: float = 0.0
    clock: Callable[[], float] = field(default=time.monotonic)

    def _bearer(self) -> str:
        if self._token and self.clock() < self._until:
            return self._token
        form = urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.secret,
            }
        ).encode()
        status, body = self.transport(
            "POST", self.token_url, form, {"Content-Type": "application/x-www-form-urlencoded"}
        )
        if status != 200:
            raise ServerError(status, body)
        got = json.loads(body)
        self._token = str(got["access_token"])
        self._until = self.clock() + max(int(got.get("expires_in", 600)) - 30, 0)
        return self._token

    def get(self, path: str) -> Any:
        return self._send("GET", path, b"", {})

    def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode()
        if compress:
            return self._send("POST", path, gzip.compress(raw), {"Content-Encoding": "gzip"})
        return self._send("POST", path, raw, {})

    def _send(self, method: str, path: str, raw: bytes, extra: dict[str, str]) -> Any:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._bearer()}",
            "X-Helper-Version": __version__,
            **extra,
        }
        status, body = self.transport(method, self.base + path, raw, headers)
        if status == 401:
            self._token = ""  # 자격이 꺼졌거나 토큰이 끝났다 — 다음에 새로 받는다
        if status >= 400:
            raise ServerError(status, body)
        return json.loads(body)
