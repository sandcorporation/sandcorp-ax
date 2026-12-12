from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from connector.replies import _subject


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("Fwd: 주문 문의", "Re: 주문 문의"),
        ("전달: Fwd: 주문 문의", "Re: 주문 문의"),
        ("FW: 주문 문의", "Re: 주문 문의"),
        ("Re: 주문 문의", "Re: 주문 문의"),
        ("주문 문의", "Re: 주문 문의"),
    ],
)
def test_reply_subject_drops_forward_heads(raw: str, want: str) -> None:
    """수동 전달로 받은 건의 답장 제목에 「Fwd:」·「전달:」을 남기지 않는다(#131-7)."""
    assert _subject(cast(Any, SimpleNamespace(subject=raw))) == want
