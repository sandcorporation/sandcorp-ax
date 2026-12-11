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
