"""쓰기 줄의 `new_only`: 같은 id 줄이 있으면 쓰지 않는다. 표시가 없는 줄은 지금처럼 고친다."""

from typing import Any

from axhelper.excel import FakeExcel, SheetMap
from axhelper.loop import Helper

SHEET = SheetMap(tab="거래처", id_col="A", columns={"name": "B"})


class _Server:
    def get(self, path: str) -> Any:
        raise AssertionError(path)

    def post(self, path: str, data: dict[str, Any], *, compress: bool = False) -> Any:
        return {}  # 쓰기 직전 확인


def _book() -> FakeExcel:
    return FakeExcel({"거래처": {1: {"A": "id", "B": "거래처"}, 2: {"A": "C001", "B": "박말순"}}})


def _write(
    book: FakeExcel, *lines: dict[str, Any], resume: bool = False
) -> tuple[str, dict[str, Any]]:
    payload = {"sheet": "customers", "lines": list(lines), "resume": resume}
    helper = Helper(_Server(), book, {"customers": SHEET})
    done = helper._write({"id": "j", "attempt": 1, "payload": payload})
    assert done is not None
    return done


def _line(code: str, name: str, **flags: bool) -> dict[str, Any]:
    return {"id": code, "cells": {"name": name}, **flags}


def test_new_only_line_never_overwrites_an_existing_row() -> None:
    book = _book()
    got = _write(book, _line("C002", "들녘농원", new_only=True), _line("C001", "새", new_only=True))
    assert got == ("mismatch", {"exists": ["C001"]})
    assert book.puts == 0 and book.book["거래처"][2]["B"] == "박말순"


def test_new_only_line_is_added_below() -> None:
    book = _book()
    outcome, _ = _write(book, _line("C002", "들녘농원", new_only=True))
    assert outcome == "done"
    assert book.saved["거래처"][3] == {"A": "C002", "B": "들녘농원"}


def test_resumed_job_only_checks_the_row_it_may_have_written() -> None:
    book = _book()
    outcome, _ = _write(book, _line("C001", "박말순", new_only=True), resume=True)
    assert outcome == "done" and book.puts == 0
    outcome, _ = _write(book, _line("C001", "다른 이름", new_only=True), resume=True)
    assert outcome == "mismatch" and book.puts == 0


def test_line_without_the_mark_still_updates_the_row() -> None:
    book = _book()
    outcome, _ = _write(book, _line("C001", "박말순2"))
    assert outcome == "done" and book.saved["거래처"][2]["B"] == "박말순2"


def test_resumed_job_rewrites_update_only_lines_and_checks_only_new_only_ones() -> None:
    """쓰는 중 막혔다 다시 온 일감: 변경 줄(update_only)은 옛 값과 대조하지 않고 다시 덮는다."""
    book = FakeExcel(
        {
            "거래처": {
                1: {"A": "id", "B": "거래처"},
                2: {"A": "C001", "B": "박말순"},
                3: {"A": "C002", "B": "들녘농원"},
            }
        }
    )
    outcome, _ = _write(
        book,
        _line("C001", "박말순2", update_only=True),
        _line("C002", "들녘농원2", update_only=True),
        resume=True,
    )
    assert outcome == "done" and book.puts == 2
    assert [book.saved["거래처"][n]["B"] for n in (2, 3)] == ["박말순2", "들녘농원2"]


def test_busy_after_the_first_line_resumes_with_new_only_checked_and_the_rest_rewritten() -> None:
    book = _book()
    book.book["거래처"][3] = {"A": "C002", "B": "들녘농원"}
    lines = [_line("C003", "새곳", new_only=True), _line("C002", "들녘농원2", update_only=True)]
    first = _write(book, *lines)  # 첫 줄을 쓴 뒤 엑셀이 바빠졌다고 치고 같은 줄로 다시 온다
    assert first[0] == "done"
    again = _write(book, *lines, resume=True)
    assert again[0] == "done"
    assert book.puts == 3  # 새 줄 C003 은 다시 쓰지 않고 C002 만 다시 덮었다
    assert book.saved["거래처"][3]["B"] == "들녘농원2"
