"""설정으로 만든 업무: DB 업무 정의(`FlowDef.spec()`) 하나를 읽는 흐름.

받은 글(메일 한 통) 하나 → 늘 건 하나. 칸은 짧은 글·긴 글·값 목록이고, 칸 「분류」(없으면 첫 값 목록
칸)의 값 목록이 분류 값 정본이다. AI 는 운영자가 쓴 지시로 빈 칸의 후보를 낸다.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import QueryDict
from sandcorp_kit.ai import prompts
from sandcorp_kit.core.principal import Principal

from intake import flows
from intake.models import FlowDef, Message

PURPOSE = "intake.config_fill"
KIND_FIELD = "분류"
# 메일로 받은 문의에서 보낸 이로 미리 채우는 칸(이름으로 찾는다). 수동 전달이면 비운다.
CUSTOMER_NAME = ("고객 이름", "고객", "이름")
CUSTOMER_MAIL = ("고객 메일", "고객 이메일", "메일", "이메일")
# 메일 답장 업무의 답장 본문 칸(이름으로 찾는다, 없으면 첫 긴 글 칸).
REPLY_TEXT = ("답장 초안", "답장", "답장 본문")

prompts.default_prompt(
    PURPOSE,
    system=(
        "업무 담당자가 받은 글에서 비어 있는 칸만 채운다. 원문에 있는 사실만 쓰고, "
        "값 목록이 있는 칸은 목록의 값 하나만 쓴다. 확실하지 않으면 null."
    ),
    template=(
        "지시:\n{{ instructions }}\n\n받은 글:\n{{ text }}\n\n채울 칸(키: 이름):\n{{ blanks }}"
    ),
    params={"max_tokens": 1024},
    output_schema={"type": "object", "additionalProperties": {"type": ["string", "null"]}},
)


def is_address(value: str) -> bool:
    try:
        validate_email(value)
    except ValidationError:
        return False
    return True


def _field(raw: Mapping[str, Any]) -> flows.Field:
    kind = raw.get("type")
    values = tuple(str(v) for v in raw.get("values") or ()) if kind == "list" else ()
    return flows.Field(str(raw["id"]), str(raw["name"]), long=kind == "long", choices=values)


def _batch_prefix(key: str) -> str:
    """묶음 코드 앞자리: 업무끼리(주문 흐름의 「B」와도) 겹치지 않게 업무 키로 정한다.

    네 글자 안에 드는 키는 그대로, 긴 키는 앞 세 글자에 키 전체로 정한 글자 하나를 붙여
    앞 네 글자가 같은 두 업무(quote·quote_as)도 달라지게 한다."""
    code = re.sub(r"[^A-Z0-9]", "", key.upper()) or "X"
    if len(code) > 4:
        code = code[:3] + _DIGITS[zlib.crc32(key.encode()) % len(_DIGITS)]
    return f"{code}X" if code == "B" else code


_DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


class ConfigFlow(flows.Flow):
    """`FlowDef` 하나 = 업무 하나. 인스턴스마다 정의가 다르다(코드 업무는 클래스가 업무)."""

    noun = "건"

    def __init__(self, spec: Mapping[str, Any]) -> None:
        self.spec = dict(spec)
        self.key = str(spec["key"])
        self.batch_prefix = _batch_prefix(self.key)
        self.label = str(spec["name"])
        self.fields = tuple(_field(f) for f in spec.get("fields") or ())
        kind = self.kind_field
        self.kinds = {v: v for v in kind.choices} if kind else {}
        source = FlowDef.Source(spec.get("source") or FlowDef.Source.PASTE)
        target = FlowDef.Target(spec.get("target") or FlowDef.Target.EXCEL)
        self.source_label = "받은 메일" if source == FlowDef.Source.MAIL else "받은 글"
        self.pipe = f"{source.label} → {target.label}"
        self.target = target
        if target == FlowDef.Target.MAIL_REPLY:
            self.writes_label = "답장 상태"
            self.waiting_label = "답장 대기"
            self.icon = "reply"
        if target == FlowDef.Target.EXCEL:
            self.sheets, self.write_sheet = (self.key,), self.key
            self.write_label = self.label

    @property
    def kind_field(self) -> flows.Field | None:
        lists = [f for f in self.fields if f.choices]
        return next((f for f in lists if f.label == KIND_FIELD), None) or next(iter(lists), None)

    def _named(self, labels: tuple[str, ...]) -> flows.Field | None:
        by_label = {f.label: f for f in self.fields if not f.choices}
        return next((by_label[n] for n in labels if n in by_label), None)

    @property
    def replies(self) -> bool:
        return self.target == FlowDef.Target.MAIL_REPLY

    @property
    def reply_to_field(self) -> flows.Field | None:
        """답장 받는 이 칸 — 「고객 메일」(없으면 비슷한 이름)."""
        return self._named(CUSTOMER_MAIL)

    @property
    def reply_text_field(self) -> flows.Field | None:
        longs = [f for f in self.fields if f.long]
        return self._named(REPLY_TEXT) or next(iter(longs), None)

    def reply(self, message: Message) -> tuple[str, str]:
        """확인한 건의 답장 (받는 이, 본문)."""
        to, text = self.reply_to_field, self.reply_text_field
        draft = message.draft if isinstance(message.draft, Mapping) else {}
        return (
            str(draft.get(to.name, "")).strip() if to else "",
            str(draft.get(text.name, "")).strip() if text else "",
        )

    def title(self, card: flows.Card) -> str:
        """직원이 전달한 답장 건은 답장 받는 고객(고칠 때 넣은 고객 메일)으로 — 직원 주소 아님."""
        draft = card.message.draft if isinstance(card.message.draft, Mapping) else {}
        if self.replies and draft.get("manual"):
            to, _ = self.reply(card.message)
            return to or flows.NO_CUSTOMER
        return super().title(card)

    def sender_fields(self, name: str, mail: str) -> dict[str, str]:
        """보낸 이로 채울 고객 칸 — 칸 「고객 이름」·「고객 메일」(없으면 비슷한 이름)."""
        out = {}
        for labels, value in ((CUSTOMER_NAME, name), (CUSTOMER_MAIL, mail)):
            found = self._named(labels)
            if found is not None and value:
                out[found.name] = value
        return out

    def drafts(self, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        draft = {"sender": "", "at": today, "kind": "", "text": text}
        return [(text, draft | {f.name: "" for f in self.fields})]

    def cards(self, messages: Sequence[Message], failed: flows.Card | None) -> list[flows.Card]:
        """AI 후보는 빈 칸에만 채워 보인다(사람이 확인해야 정해진다)."""
        out = []
        for m in messages:
            if failed and failed.message.pk == m.pk:
                out.append(failed)
                continue
            ai = m.ai if isinstance(m.ai, Mapping) else {}
            filled = {k: v for k, v in ai.items() if v and not m.draft.get(k)}
            out.append(flows.Card(m, {**m.draft, **filled}))
        return out

    def failed_card(self, message: Message, post: QueryDict, error: flows.Missing) -> flows.Card:
        card = super().failed_card(message, post, error)
        card.draft = {**message.draft, **{f.name: post.get(f.name, "") for f in self.fields}}
        return card

    def _bad(self, values: Mapping[str, str]) -> list[dict[str, str]]:
        bad = [
            {"field": f.name, "msg": f.label}
            for f in self.fields
            if not values.get(f.name) or (f.choices and values[f.name] not in f.choices)
        ]
        to = self.reply_to_field if self.replies else None
        if to is not None and values.get(to.name) and not is_address(values[to.name]):
            bad.append({"field": to.name, "msg": f"{to.label} 주소 형식"})
        return bad

    def confirm(self, message: Message, post: QueryDict, by: AbstractBaseUser) -> flows.Confirmed:
        values = {f.name: str(post.get(f.name, "")).strip() for f in self.fields}
        if bad := self._bad(values):
            raise flows.Missing(bad)
        kind = self.kind_field
        message.draft = {**message.draft, **values, "kind": values[kind.name] if kind else ""}
        writes = [message.pk] if self.write_sheet or self.replies else []
        return flows.Confirmed(data=values, writes=writes)

    def rework(
        self, message: Message, post: QueryDict, action: str, principal: Principal | None = None
    ) -> bool:
        """보류: 고친 칸을 남긴다(#394). 손대지 않은 AI 후보는 초안에 넣지 않는다."""
        if action != "keep":
            return False
        ai = message.ai if isinstance(message.ai, Mapping) else {}
        posted = {f.name: str(post[f.name]).strip() for f in self.fields if f.name in post}
        kept = {k: v for k, v in posted.items() if message.draft.get(k) or v != ai.get(k)}
        message.draft = {**message.draft, **kept}
        if kind := self.kind_field:
            message.draft["kind"] = message.draft.get(kind.name, "")
        flows.save_draft(message, update_fields=[])
        return True

    def missing(self, message: Message) -> list[dict[str, str]]:
        form = self.confirm_form(message)
        return self._bad({f.name: str(form.get(f.name, "")).strip() for f in self.fields})

    def write_rows(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        rows = Message.objects.filter(pk__in=ids)
        return [
            {"id": m.pk, "cells": {f.name: m.draft.get(f.name, "") for f in self.fields}}
            for m in rows
        ]

    def ai_ask(self, message: Message, skip: Iterable[str]) -> flows.AiAsk | None:
        skip = set(skip)
        draft = message.draft if isinstance(message.draft, Mapping) else {}
        wanted = [f for f in self.fields if f.name not in skip and not draft.get(f.name)]
        if not wanted:
            return None
        blanks = "\n".join(
            f"- {f.name}: {f.label}" + (f" (값: {', '.join(f.choices)})" if f.choices else "")
            for f in wanted
        )
        variables = {"instructions": str(self.spec.get("ai") or ""), "text": message.text}
        return flows.AiAsk(PURPOSE, variables | {"blanks": blanks}, [f.name for f in wanted])

    def ai_found(self, ask: flows.AiAsk, answer: object) -> dict[str, Any]:
        if not isinstance(answer, Mapping):
            return {}
        by_name = {f.name: f for f in self.fields}
        found = {}
        for name in ask.wanted:
            value = answer.get(name)
            field = by_name.get(name)
            if not isinstance(value, str) or not value.strip() or field is None:
                continue
            if field.choices and value.strip() not in field.choices:
                continue
            found[name] = value.strip()
        return found
