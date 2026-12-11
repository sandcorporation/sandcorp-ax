"""단가표에 없는 품목도 원문의 품목 이름·수량·단위가 줄 후보로 보이고, 줄 원문·밑줄에
거래처 이름·날짜 말이 들지 않는다(#267). 화면이 타는 길(붙여넣기 뷰 → 초안 → 카드)로 본다."""

import re
from datetime import UTC, datetime
from typing import cast

from sandcorp_kit.ai.providers import AnthropicProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.outbound.transport import Transmitter

from accounts.testing import Seat
from intake import shell
from intake.models import Message
from orders import parser as P
from orders.tests.test_ai_recorded import Recorded

T0 = datetime(2026, 4, 14, 0, 0, tzinfo=UTC)
TEXT = "김철수 사장님 모레 오전에 복합비료 20포 하고 상토 10포 보내주세요. 주소는 솔내읍 1번지예요."
NOT_ITEM = ("김철수", "사장님", "모레", "오전에", "솔내읍", "번지", "하고")


def _paste(seat: Seat, *, ai: str | None = None) -> tuple[Message, str]:
    """단가표 빈 테넌트에 붙여넣고 카드 화면을 연다. `ai` 면 녹화 응답으로 AI 단계까지."""
    with use_clock(FixedClock(T0)):
        if ai is None:
            assert seat.client.post(seat.url(), {"text": TEXT}).status_code == 303
        else:
            provider = AnthropicProvider(
                {},
                account=AccountRef("ai.provider", "anthropic", "default", "default"),
                transport=cast(Transmitter, Recorded(ai)),
            )
            with llm_provider.override({"fake": provider}):
                assert seat.client.post(seat.url(), {"text": TEXT}).status_code == 303
                worker.run_once("test")
    with with_tenant(seat.tenant):
        (message,) = Message.objects.all()
        url = shell.case_url(message)
    page = seat.client.get(url)
    assert page.status_code == 200
    return message, page.content.decode()


def _shown(html: str) -> dict[str, list[str]]:
    blank = r'name="code-\d+"[^>]*>\s*<option value="">([^<]*)</option>'
    return {
        "item": re.findall(blank, html),
        "qty": re.findall(r'name="qty-\d+"[^>]*value="([^"]*)"', html),
        "unit": re.findall(r'name="unit-\d+"[^>]*value="([^"]*)"', html),
        "raw": re.findall(r"원문 「([^」]*)」", html),
        "mark": re.findall(r'<mark class="hl">([^<]*)</mark>', html),
    }


def _assert_screen(message: Message, html: str) -> None:
    shown = _shown(html)
    assert shown["item"] == ["복합비료 · 단가표에 없음", "상토 · 단가표에 없음"]
    assert shown["qty"] == ["20", "10"] and shown["unit"] == ["포", "포"]
    assert shown["raw"] == ["복합비료 20포", "상토 10포 보내주세요"]
    assert shown["mark"] and all(
        word not in text for text in shown["raw"] + shown["mark"] for word in NOT_ITEM
    )
    # 단가표에 없는 품목은 코드가 비어 확인 전 상태로 남는다(사람이 고른다).
    assert [line["code"] for line in message.draft["lines"]] == [None, None]


def test_단가표가_비어도_화면_품목_줄에_이름_수량_단위가_채워진다(
    two_tenants: tuple[Seat, Seat],
) -> None:
    a, _ = two_tenants
    _assert_screen(*_paste(a))


def test_녹화한_AI_응답을_받은_뒤에도_품목_줄이_그대로다(two_tenants: tuple[Seat, Seat]) -> None:
    a, _ = two_tenants
    message, html = _paste(a, ai="orders-fill-ok.json")
    assert message.ai["party"]["name"] == "김철수"
    _assert_screen(message, html)


def test_흐린_말로_걸린_품목도_거래처_날짜_말은_뺀다() -> None:
    """「비료」 같은 흐린 말이 있는 기준 자료에서도 품목 이름·원문만 남는다(단위 시험, DB 없음)."""
    ref = P.Reference(vague=(P.Vague("비료", ("F01",), "비료 종류가 없음"),))
    draft = P.parse(ref, TEXT, today="2026-04-14")
    assert [(x.raw, x.item, x.qty, x.unit) for x in draft.lines] == [
        ("복합비료 20포", "복합비료", 20, "포"),
        ("상토 10포 보내주세요", "상토", 10, "포"),
    ]
    assert draft.lines[0].item_reason == "「복합비료」 — 비료 종류가 없음"
