"""흐름 꽂개와 등록부.

흐름은 업무 하나(붙여넣은 글 → 초안 → 확인 → 쓰기)다. 확인할 건·원장·쓰기 상태·출력 틀·AI 단계는
틀이 맡고, 흐름은 아래 자리를 채운다. 코드 업무는 `register` 로 등록하고, 테넌트의 DB 업무 정의
(`FlowDef`)는 `ConfigFlow` 하나가 읽는다. 등록부는 (문맥 테넌트, 키)로 찾는다 — `find`.

- 초안 칸 정의와 검사: `fields`·`kinds`·`card_template`, 확인 때 `Missing`
- 저장된 초안 그대로 확인(Slack): `confirm_form`·`missing`
- 거래처(선택): `customer_code`·`customer_named`. 초안은 `save_draft` 로만 저장한다
- 원문 → 초안: `drafts`
- 후보 찾기: `cards`(확인할 건에 그릴 값)·`ai_ask`·`ai_found`
- 어댑터 쓰기 내용과 원래 줄 찾기: `write_sheet`·`write_rows`·`sheets`·`on_snapshot`
- 건에 딸린 판단(선택): `on_ready`·`on_skip`·`on_restore`·`lock_confirm`·`write_held`·`held_count`·
  `card_context`
- 출력물(선택): `output` 에 흐름의 화면을 걸고 `intake.printing` 을 쓴다
- 확인 필요 보기(선택): `review` 에 흐름이 모을 것을 보이는 화면을 걸고 `review_count` 로 센다
- 화면에 그릴 말: `noun`·`pipe`·`summary`·`flags`·`alerts`·`evidence`·`ok_label`·`kind_label`
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.http import HttpRequest, QueryDict
from sandcorp_kit.core.principal import Principal

from intake.models import FlowSettings, Message, Paste


@dataclass(frozen=True)
class Field:
    """초안 칸 하나(AI가 하지 않는 일을 고를 때도 쓴다). `long` 이면 여러 줄 칸."""

    name: str
    label: str
    long: bool = False
    choices: tuple[str, ...] = ()  # 값 목록 칸이면 고를 값들


@dataclass(frozen=True)
class Slot:
    """흐름이 틀의 자리(출력물·확인 필요 보기)에 꽂는 화면: URL 이름, 표시 이름."""

    url: str
    label: str


@dataclass(frozen=True)
class Flag:
    """확인할 건 줄에 붙는 표시. `tone` 은 neutral·info·warning·danger·ai."""

    text: str
    tone: str = "neutral"
    working: bool = False  # AI 후보를 아직 묻는 중 — 끝나면 화면이 이 표시를 바꾼다


@dataclass(frozen=True)
class Alert:
    """초안 위 경고 한 줄. `tone` 은 info·warning·danger."""

    title: str
    body: str
    tone: str = "warning"
    at_ok: bool = False  # 초안 위가 아니라 확인 단추 자리에 보인다


@dataclass
class Card:
    """확인 전 한 건을 그리는 값. `extra` 는 흐름 몫(중복·답할 정보 등)."""

    message: Message
    draft: Any
    errors: list[str] = field(default_factory=list)
    dups: list[str] = field(default_factory=list)  # 장부 중복 줄 — 빈 칸과 다른 까닭
    missing: set[str] = field(default_factory=set)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """초안의 처리 종류 키(없으면 빈 글)."""
        d = self.draft
        value = d.get("kind") if isinstance(d, Mapping) else getattr(d, "kind", "")
        return str(value or "")


@dataclass(frozen=True)
class HandoffNote:
    to: str
    customer: str
    text: str
    reason: str


@dataclass(frozen=True)
class Confirmed:
    """확인 결과. `data` 는 원장 확인 줄에 그대로, `writes` 는 어댑터로 쓸 항목 id."""

    data: dict[str, Any]
    writes: list[str] = field(default_factory=list)
    handoffs: list[HandoffNote] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    new_customer: bool = False  # 사본에 아직 없는 거래처 — 넘길 일을 이름으로 잇지 않는다


class Missing(Exception):
    """확인할 수 없음: 빈 칸들. 항목마다 {"field": 칸 이름, "msg": 보일 말}."""

    def __init__(self, missing: list[dict[str, str]]) -> None:
        super().__init__(", ".join(m["msg"] for m in missing))
        self.missing = missing


SCREEN = "screen"  # `Flow.missing` 의 칸 이름: 빈 칸이 아니라 화면에서 확인할 표시
SEEN_MISSED = "seen-missed"  # 빠진 건일 수 있는 줄을 봤다는 폼 칸. 값은 화면이 보인 줄의 `digest`


def digest(lines: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


class Stale(Exception):
    """카드 폼이 본 초안이 지금 초안과 다르다 — 그 폼은 저장하지 않는다."""


def version(message: Message) -> str:
    """저장한 초안의 판. 카드가 싣고 가면 `services.check_card` 가 견준다."""
    text = json.dumps(of(message).versioned(message.draft), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class AiAsk:
    """AI 단계에 물을 것: 프롬프트 목적, 변수, 물은 칸."""

    purpose: str
    variables: dict[str, str]
    wanted: list[str]
    # 키트 `service.run(thinking=)` — 저장된 프롬프트 판의 params 보다 앞선다.
    # None 이면 판·키트 기본.
    thinking: str | None = None


NO_SENDER = "보낸 사람 없음"
NO_CUSTOMER = "고객 메일 없음"  # 직원이 전달한 문의 건에 고객 메일을 아직 안 넣었을 때
PURGED_NAME = "지운 건"  # 보관 기한이 지나 원문을 비운 건
UNNAMED = (NO_SENDER, NO_CUSTOMER, PURGED_NAME)  # 「누구 건」 이름이 아닌 것들


@dataclass(frozen=True)
class LooseWrite:
    """건 없이 엑셀에 갈 일감(단가 등)."""

    id: str  # 일감 id
    label: str
    writing: bool = False  # 도우미가 쓰는 중
    closed: bool = False  # 오늘 사람이 「직접 넣음」으로 닫았다

    @property
    def state(self) -> str:
        """쓰기 상태의 갈래(`intake.views.WRITE_STATES`)."""
        if self.closed:
            return "manual"
        return "writing" if self.writing else "waiting"


class Flow:
    """흐름의 기본값. 흐름은 이것을 이어받아 필요한 자리만 채운다."""

    key: str = ""
    label: str = ""
    kinds: Mapping[str, str] = {}
    fields: Sequence[Field] = ()
    card_template: str = "intake/_card.html"  # 칸마다 글 상자 하나
    batch_prefix: str = "B"  # 묶음 이름 앞자리(B-1210-03)
    noun: str = "글"  # 「확인할 글이 없습니다」의 글
    icon: str = "flow"  # 메뉴 아이콘(web/_icon.html) — 업무마다 달라 보이게(#203)
    source_label: str = "받은 글"  # 원문 머리
    pipe: str = ""  # 들어오는 곳 → 쓰는 곳(사이드 메뉴)
    waiting_label: str = "쓰기 대기"  # 확인함 빈 화면에서 세는 대기 건 이름
    writes_label: str = "쓰기 상태"  # 쓰기 상태 화면·메뉴 이름(메일 답장 업무는 「답장 상태」)
    ok_labels: Mapping[str, str] = {}  # 처리 종류 → 확인 단추 글(없는 종류는 「확인」)
    kind_tones: Mapping[str, str] = {}  # 건 종류 → 배지 tone(없으면 neutral)
    output: Slot | None = None  # 출력물 화면
    review: Slot | None = None  # 확인 필요 보기 화면
    directory: Slot | None = None  # 기준 자료를 찾아보는 화면(읽기 전용)
    words: Slot | None = None  # 글의 말을 코드로 잇는 사전 화면(`flow.manage`)
    extra_writes: Slot | None = None  # 쓰기 상태의 둘째 갈래: 업무가 따로 쓰는 장부
    extra_writes_scope: str = ""  # 그 갈래를 보는 권한
    # 「확인」 뒤에 붙는 흐름의 단추들. 「확인」 앞에 두면 Enter 가 그 단추를 누른다.
    card_actions_template: str = ""
    sheets: Sequence[str] = ()  # 흐름이 쓰는 종류 키(사본 키)
    write_sheet: str = ""
    write_label: str = ""  # 쓰는 장부 이름(쓰기 상태 화면)
    spec: Mapping[str, Any] = {}  # DB 업무 정의(`ConfigFlow`), 코드 업무는 빈 값
    exports: bool = False  # 쓰기 대기를 엑셀로 내려받고 여럿을 「직접 넣음」으로 닫는 업무

    def versioned(self, draft: Mapping[str, Any]) -> Any:
        """초안 판(`version`)이 견주는 부분."""
        return draft

    def export(self, ids: Sequence[str]) -> bytes:
        """대기 쓰기의 줄 id 들(과 이 흐름의 `loose_writes`)을 엑셀 장부 꼴의 파일로."""
        raise NotImplementedError

    def unpriced(self, ids: Sequence[str]) -> int:
        """`export(ids)` 파일에서 단가가 빈 줄 수."""
        return 0

    def loose_writes(self) -> list[LooseWrite]:
        return []

    def drafts(self, text: str, today: str) -> list[tuple[str, dict[str, Any]]]:
        """붙여넣은 글 → 건마다 (원문, 초안). 일감으로 읽는 업무는 원문 전체를 담은 빈 건 하나."""
        raise NotImplementedError

    reading_state: str = ""  # 접수 때 건의 읽기 상태(`Message.Reading`). 빈 값은 바로 읽는 업무

    def queue_read(self, paste: Paste, principal: Principal) -> bool:
        """접수한 묶음을 읽는 일감을 남긴다(부른 쪽 트랜잭션). 맡았으면 True — 읽기가 끝날 때
        AI 후보·카드 자리(`intake.ai.ready`)는 흐름이 부른다."""
        return False

    def loose(self, paste: Paste) -> list[str]:
        """묶음에서 어느 건에도 들지 않은 원문 줄."""
        return []

    def missed(self, paste: Paste) -> list[str]:
        """`loose` 가운데 빠진 건일 수 있는 줄. 남아 있으면 직원이 봤다고 해야 묶음이 끝난다."""
        return []

    def page_context(self) -> dict[str, Any]:
        return {}

    def extra_writes_count(self) -> int:
        """둘째 갈래에서 끝나지 않은 쓰기 수."""
        return 0

    def cards(self, messages: Sequence[Message], failed: Card | None) -> list[Card]:
        return [
            failed if failed and failed.message.pk == m.pk else Card(m, m.draft) for m in messages
        ]

    def failed_card(self, message: Message, post: QueryDict, error: Missing) -> Card:
        return Card(
            message,
            message.draft,
            errors=[m["msg"] for m in error.missing if not m["field"].endswith(".dup")],
            dups=[m["msg"] for m in error.missing if m["field"].endswith(".dup")],
            missing={m["field"] for m in error.missing},
        )

    def confirm(self, message: Message, post: QueryDict, by: AbstractBaseUser) -> Confirmed:
        """사람이 고친 값으로 확인. 빈 칸이면 `Missing`. `message.draft` 를 고쳐 둔다."""
        raise NotImplementedError

    def confirm_form(self, message: Message) -> QueryDict:
        """저장된 초안을 확인 폼 값으로 — 화면이 미리 채워 보내는 값(AI 후보는 넣지 않는다)."""
        draft = message.draft if isinstance(message.draft, Mapping) else {}
        form = QueryDict(mutable=True)
        for f in self.fields:
            form[f.name] = str(draft.get(f.name) or "")
        return form

    def missing(self, message: Message) -> list[dict[str, str]]:
        """확인하지 않고 저장된 초안의 빈 필수 칸만(`Missing` 과 같은 판정). 애매 칸도 빈 칸.

        기본은 칸마다 값이 있나만 본다. `confirm` 이 더 따지는 흐름은 덮어쓴다.
        """
        form = self.confirm_form(message)
        return [
            {"field": f.name, "msg": f.label}
            for f in self.fields
            if not str(form.get(f.name, "")).strip()
        ]

    def notices(self, message: Message) -> list[Alert]:
        """초안 값에 담기지 않은 것을 알리는 말 — 확인 화면과 Slack 카드에 함께 보인다."""
        return []

    def screen_marks(self, message: Message) -> list[str]:
        """카드를 안 보고는 확인할 수 없게 하는 표시들(Slack 카드에 그대로 보인다)."""
        return []

    def customer_code(self, draft: Mapping[str, Any]) -> str:
        """초안에서 정해진 거래처 코드(후보는 아니다). 모르면 빈 글."""
        return ""

    def customer_named(self, name: str) -> str:
        """이 흐름의 거래처 사본에 이름이 `name` 인 곳이 하나뿐이면 그 코드, 아니면 빈 글."""
        return ""

    def customer_url(self, code: str) -> str:
        """그 거래처의 상세 화면 주소. 거래처 화면이 없는 흐름은 빈 글."""
        return ""

    def headline(self, message: Message) -> str:
        """초안 없이 원문만으로 한 줄(버린 건 목록 등). 무슨 건인지(누구·무엇)가 앞에 온다."""
        return message.text

    def rework(
        self, message: Message, post: QueryDict, action: str, principal: Principal | None = None
    ) -> bool:
        """확인 말고 초안만 고치는 동작(예: 줄 더하기). 맡았으면 고친 초안을 저장하고 True."""
        return False

    def on_ready(self, message: Message) -> None:
        """받은 건이 AI 후보 채움까지 끝났다(카드에 넣기 전). 부른 쪽 트랜잭션에서 돈다."""

    def on_confirm(self, message: Message, by: AbstractBaseUser) -> None:
        """건을 확인했다(건 상태·초안을 저장한 뒤). 부른 쪽 트랜잭션에서 돈다."""

    def on_skip(self, message: Message, by: AbstractBaseUser) -> None:
        """건을 버렸다(건너뛰기·흐름이 버림). 부른 쪽 트랜잭션에서 돈다."""

    def on_restore(self, message: Message) -> None:
        """버린 건을 되살렸다."""

    def lock_confirm(self, message_id: str) -> None:
        """확인이 건을 잠그기 전에 흐름이 먼저 잠글 것."""

    def write_held(self, message: Message) -> bool:
        """방금 확인한 건의 장부 쓰기를 지금 만들지 않는가(흐름이 나중에 만든다)."""
        return False

    def held_count(self) -> int:
        """확인했지만 장부 쓰기를 아직 만들지 않은 건 수(`write_held`)."""
        return 0

    def card_context(self, request: HttpRequest, card: Card) -> dict[str, Any]:
        """고른 건을 그릴 때 요청한 사람에 따라 달라지는 값."""
        return {}

    def write_rows(self, ids: Sequence[str]) -> list[dict[str, Any]]:
        """어댑터가 쓸 줄들: [{"id": 원래 줄을 찾는 id, "cells": {칸: 값}}]."""
        return []

    def row_problem(self, sheet: str, key: str, values: Mapping[str, Any]) -> str:
        """올린 파일의 줄 하나를 기준 자료로 담지 못하는 까닭(담을 수 있으면 빈 글)."""
        return ""

    def on_snapshot(self, sheet: str, rows: list[dict[str, Any]]) -> None:
        """어댑터가 읽어 온 시트(id 가 겹치지 않는 줄)를 흐름 기준 자료로."""

    def review_count(self) -> int | None:
        """확인 필요 보기에 모인 수(메뉴 옆 숫자)."""
        return None

    def title(self, card: Card) -> str:
        """확인할 건 줄·쓰기 상태 줄의 제목(누구 건인가)."""
        from intake import retention  # 보관 기한을 다루는 쪽이 이 모듈을 끌어온다

        if not card.message.text and retention.expired(card.message.paste):
            return PURGED_NAME
        return self.sender(card) or NO_SENDER

    def sender(self, card: Card) -> str:
        """원문 보낸 사람(없으면 빈 글)."""
        draft = card.message.draft if isinstance(card.message.draft, Mapping) else {}
        return str(draft.get("sender") or "")

    def delivery(self, card: Card) -> str | None:
        """카드에 보일 배송일(빈 글은 미정). 배송일이 없는 흐름은 None."""
        return None

    def summary(self, card: Card) -> str:
        """확인할 건 줄·쓰기 상태 줄의 한 줄 요약."""
        return " · ".join(self.items(card))

    def items(self, card: Card) -> list[str]:
        """품목(내용) 줄들 — Slack 카드가 앞 몇 줄을 보인다."""
        draft = card.draft if isinstance(card.draft, Mapping) else {}
        return [str(draft[f.name]) for f in self.fields if draft.get(f.name)]

    def customer(self, card: Card) -> str:
        """누구 건인가(거래처). 모르면 빈 글 — 카드가 「거래처 미정」으로 보인다."""
        title = self.title(card)
        return "" if title in UNNAMED else title

    def flags(self, card: Card) -> list[Flag]:
        draft = card.draft if isinstance(card.draft, Mapping) else {}
        return [Flag("넘길 일", "info")] if draft.get("handoffs") else []

    def alerts(self, card: Card) -> list[Alert]:
        draft = card.draft if isinstance(card.draft, Mapping) else {}
        return [Alert("확인하세요.", str(w)) for w in draft.get("warnings") or []]

    def evidence(self, card: Card) -> list[str]:
        """원문에서 강조할 구절(초안 값의 근거)."""
        draft = card.draft if isinstance(card.draft, Mapping) else {}
        return [str(draft[f.name]) for f in self.fields if draft.get(f.name)]

    def ok_label(self, card: Card) -> str:
        return self.ok_labels.get(card.kind, "확인")

    def kind_label(self, card: Card) -> str:
        return self.kinds.get(card.kind, "")

    def ai_ask(self, message: Message, skip: Iterable[str]) -> AiAsk | None:
        return None

    def ai_found(self, ask: AiAsk, answer: object) -> dict[str, Any]:
        return {}


class Unknown(LookupError):
    """문맥 테넌트에 없는 업무 키 — 화면은 404. 첫 흐름으로 넘어가지 않는다."""


_flows: dict[str, Flow] = {}


def register(flow: Flow) -> Flow:
    _flows[flow.key] = flow
    return flow


def unregister(key: str) -> None:
    _flows.pop(key, None)


def code_keys() -> frozenset[str]:
    """코드 업무 키 — DB 업무 키로 쓸 수 없다."""
    return frozenset(_flows)


def _configured(spec: Mapping[str, Any]) -> Flow:
    from intake.config_flow import ConfigFlow

    return ConfigFlow(spec)


def available() -> list[Flow]:
    """문맥 테넌트의 업무: 코드 업무(등록 순서) 뒤에 그 테넌트 DB 정의(만든 순서)."""
    from intake.models import FlowDef

    return [*_flows.values(), *(_configured(d.spec()) for d in FlowDef.objects.all())]


def find(key: str) -> Flow:
    """(문맥 테넌트, 키)의 업무. 없으면 `Unknown` — 다른 테넌트 정의는 보이지 않는다."""
    from intake.models import FlowDef

    if key in _flows:
        return _flows[key]
    found = FlowDef.objects.filter(key=key).first() if key else None
    if found is None:
        raise Unknown(key)
    return _configured(found.spec())


def enabled() -> list[Flow]:
    """켜진 업무(정본 `FlowSettings.enabled`). 줄이 없는 업무는 켜짐."""
    off = set(FlowSettings.objects.filter(enabled=False).values_list("flow", flat=True))
    return [f for f in available() if f.key not in off]


def current() -> Flow:
    """업무를 고르지 않은 화면의 업무: 첫 켜진 업무, 없으면 첫 업무."""
    return next(iter(enabled()), None) or available()[0]


def choices() -> list[tuple[str, str]]:
    return [(f.key, f.label) for f in available()]


def for_paste(paste: Paste) -> Flow:
    """받은 묶음의 업무. DB 업무는 받을 때의 정의(`Paste.spec`) 그대로 — 고친 정의는 뒤 건부터."""
    if paste.spec:
        return _configured(paste.spec)
    return _flows.get(paste.flow) or next(iter(_flows.values()))


def of(message: Message) -> Flow:
    return for_paste(message.paste)


def save_draft(message: Message, update_fields: Sequence[str] | None = None) -> None:
    """초안을 저장하는 한 곳: 초안에서 낸 거래처 코드를 같이 저장한다.

    `update_fields` 를 주면 그 칸과 초안·거래처 코드만, 없으면 건 전체를 저장한다.
    """
    message.customer_code = of(message).customer_code(message.draft)
    if update_fields is not None:
        update_fields = [*update_fields, "draft", "customer_code"]
    message.save(update_fields=update_fields)


def customer_named(name: str) -> str:
    """거래처 사본을 가진 코드 업무에 묻는다. 이름이 정확히 한 곳일 때만 코드."""
    return next((code for f in _flows.values() if (code := f.customer_named(name))), "")


def customer_url(code: str) -> str:
    """거래처 코드(`customer_code`·`customer_named`)의 상세 화면 주소. 거래처 화면을 가진 코드
    업무가 등록돼 있어야 한다."""
    url = next((url for f in _flows.values() if (url := f.customer_url(code))), "")
    if not url:
        raise RuntimeError("거래처 화면을 가진 업무가 등록되지 않았습니다")
    return url


def mail_subject(message: Message) -> str:
    """메일로 받은 건의 메일 제목(메일이 아니거나 제목이 없으면 빈 글)."""
    draft = message.draft if isinstance(message.draft, Mapping) else {}
    if message.paste.source != Paste.Source.MAIL:
        return ""
    return str(draft.get("subject") or "")


def label_of(message: Message) -> str:
    """알림·단추 이름에 쓰는 「n번 이름」."""
    return f"{message.position + 1}번 {of(message).title(Card(message, message.draft))}"


def for_sheet(sheet: str) -> list[Flow]:
    return [f for f in available() if sheet in f.sheets]


def row_problem(sheet: str, key: str, values: Mapping[str, Any]) -> str:
    """그 사본을 쓰는 업무들이 올린 파일의 줄에 대는 까닭(첫 것). 없으면 빈 글."""
    return next((p for f in for_sheet(sheet) if (p := f.row_problem(sheet, key, values))), "")


def copied(sheet: str, rows: list[dict[str, Any]]) -> None:
    """사본을 새로 받았다 — 그 사본을 쓰는 업무마다 `on_snapshot`."""
    for f in for_sheet(sheet):
        f.on_snapshot(sheet, rows)
