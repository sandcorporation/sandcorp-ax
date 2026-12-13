"""녹화한 실제 응답(claude-haiku-5-5)으로 주문 채우기 AI 를 끝까지(#259).

키트의 Anthropic 어댑터가 응답 본문을 읽는다 — 가짜 제공자가 아니라 전송기만 바꾼다.
- `orders-fill-ok.json`: 운영 자격으로 받은 응답(생각 블록 + JSON 글, `end_turn`). id·서명만 바꿨다.
- `orders-fill-truncated.json`: 같은 응답 꼴에 첫 운영 호출처럼 출력 512·`max_tokens` 로 잘린 것.
"""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from sandcorp_kit.ai import service
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import AnthropicProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.outbound.transport import Reply, Transmitter

from accounts.testing import Seat
from intake.models import LedgerEntry, Message
from orders import ai

pytestmark = pytest.mark.usefixtures("old_drafts")

RECORDED = Path(__file__).parent / "data" / "recorded"
TEXT = "김철수 사장님 내일 오전에 복합비료 20포 하고 상토 10포 보내주세요. 주소는 솔내읍 1번지예요."


class Recorded:
    """녹화한 본문을 돌려주는 전송기. 보낸 요청 본문을 남긴다."""

    def __init__(self, name: str) -> None:
        self.body = (RECORDED / name).read_bytes()
        self.sent: list[dict[str, Any]] = []

    def fetch(self, url: str, *, body: bytes | None = None, **_: object) -> Reply:
        self.sent.append(json.loads(body or b"{}"))
        return Reply(200, {"content-type": "application/json"}, self.body, url)


def _run(seat: Seat, name: str) -> tuple[Recorded, Message, AiRun]:
    wire = Recorded(name)
    provider = AnthropicProvider(
        {},
        account=AccountRef("ai.provider", "anthropic", "default", "default"),
        transport=cast(Transmitter, wire),
    )
    with llm_provider.override({"fake": provider}):
        assert seat.client.post(seat.url(), {"text": TEXT}).status_code == 303
        worker.run_once("test")
    with with_tenant(seat.tenant):
        (message,) = Message.objects.all()
        (run,) = AiRun.objects.all()
        return wire, message, run


def test_정상_응답은_주문처_후보가_되고_생각은_끈다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    wire, message, run = _run(a, "orders-fill-ok.json")
    (sent,) = wire.sent
    assert sent["thinking"] == {"type": "disabled"}
    assert sent["max_tokens"] == ai.ANSWER_TOKENS
    assert run.status == AiRun.Status.OK and not service.truncated(run)
    assert message.ai["party"]["name"] == "김철수"
    assert message.ai["party"]["address"] == "솔내읍 1번지"


def test_잘린_응답은_잘림_오류_코드로_남는다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    _, message, run = _run(a, "orders-fill-truncated.json")
    assert run.status == AiRun.Status.ERROR
    assert run.error_code == service.OUTPUT_TRUNCATED and service.truncated(run)
    assert not message.ai
    with with_tenant(a.tenant):
        (entry,) = LedgerEntry.objects.filter(action=LedgerEntry.Action.AI_SUGGESTED)
    assert entry.data["error_code"] == service.OUTPUT_TRUNCATED
