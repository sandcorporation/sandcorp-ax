#!/usr/bin/env python3
"""앱이 기대는 방향을 지킨다(#477). 표준 라이브러리만 — `make ci-lint` 가 돌린다.

`ORDER` 의 뒤 앱은 앞 앱을 쓸 수 있고, 앞 앱은 뒤 앱을 모른다. 보는 것:

- Python 의 `import`(함수 안 포함)와 `import_module`·`import_string`·`apps.get_model` 의 글자 인자
- Python 의 URL 이름(`앱:이름`)·템플릿 이름(`앱/….html`)·모형 이름(`앱.모형`) 글자
- 템플릿의 `{% url %}`·`{% extends %}`·`{% include %}`·`{% load %}`

아래 앱이 위 앱의 일을 불러야 하면 위 앱의 `apps.py` `ready()` 가 아래 앱의 자리에 꽂는다.
시험(`tests/`)과 마이그레이션은 보지 않는다. 풀 수 없는 고리는 `KEPT` 에 까닭과 함께 적고,
그 고리가 사라지면 이 검사가 줄을 지우라고 알린다.

- `axhelper`: 고객사 PC 에서 Django 없이 돈다 — 아무 앱도 import 하지 않아 맨 아래.
- `config`: 설정·URL 로 모두를 조립한다 — 맨 위.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterable, Iterator, Set
from pathlib import Path

ORDER = (
    "axhelper",
    "web",
    "mailgate",
    "accounts",
    "connector",
    "intake",
    "proposals",
    "orders",
    "slack",
    "config",
)
NOT_APPS = frozenset({"scripts", "deploy", "var", "node_modules", "docs", "test-results"})
SKIP_DIRS = frozenset({"tests", "migrations", "__pycache__"})
LABELS = {"ax_slack": "slack"}  # Django app label 이 폴더 이름과 다른 앱

# (파일, 적힌 것) → 남긴 까닭
KEPT: dict[tuple[str, str], str] = {
    ("connector/models.py", "모형 이름 'intake.Message'"): (
        "`Write.message` 가 `intake.Message` 를 가리키는 FK — 풀려면 마이그레이션이 필요하다"
    ),
}

TAG = re.compile(r"{%-?\s*(url|extends|include|load)\s+(.*?)-?%}", re.DOTALL)
QUOTED = re.compile(r"""^\s*['"]([^'"]+)['"]""")
BY_STRING = frozenset({"import_module", "import_string", "get_model", "__import__"})
KNOWN = frozenset(ORDER) | frozenset(LABELS)


def app_dirs(root: Path) -> list[str]:
    return sorted(
        d.name
        for d in root.iterdir()
        if d.is_dir()
        and not d.name.startswith(".")
        and d.name not in NOT_APPS
        and any(d.rglob("*.py"))
    )


def sources(root: Path, app: str, pattern: str) -> Iterator[Path]:
    for path in sorted((root / app).rglob(pattern)):
        if not SKIP_DIRS & set(path.relative_to(root).parts):
            yield path


def url_names(root: Path) -> dict[str, str]:
    """`config/urls.py` 가 이름을 직접 붙인 길(`ops_flow` 따위) → 그 화면이 있는 앱."""
    found: dict[str, str] = {}
    path = root / "config" / "urls.py"
    if not path.exists():
        return found
    tree = ast.parse(path.read_text())
    where: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                where[alias.asname or alias.name] = node.module.split(".")[0]
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = next((k.value for k in node.keywords if k.arg == "name"), None)
        if node.func.id != "path" or len(node.args) < 2 or not isinstance(name, ast.Constant):
            continue
        view = node.args[1]
        while isinstance(view, ast.Attribute):
            view = view.value
        if isinstance(view, ast.Name) and view.id in where:
            found[str(name.value)] = where[view.id]
    return found


def called(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def template_libraries(root: Path, apps: Iterable[str]) -> dict[str, str]:
    """`{% load 이름 %}` 의 이름 → 그 태그 모듈이 있는 앱."""
    return {
        p.stem: app
        for app in apps
        for p in (root / app / "templatetags").glob("*.py")
        if p.stem != "__init__"
    }


def python_refs(
    tree: ast.AST, urls: dict[str, str], apps: Set[str] = KNOWN
) -> Iterator[tuple[int, str, str]]:
    """(줄, 가리키는 앱, 적힌 것). `scripts/ci/affected.py`(시험 고르기)도 쓴다."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0], f"import {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = ", ".join(a.name for a in node.names)
            yield node.lineno, node.module.split(".")[0], f"from {node.module} import {names}"
        elif isinstance(node, ast.Call) and called(node) in BY_STRING | {"reverse", "redirect"}:
            for arg in node.args:
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    continue
                if called(node) in BY_STRING:
                    yield arg.lineno, arg.value.split(".")[0], f"{called(node)}({arg.value!r})"
                elif arg.value in urls:
                    yield arg.lineno, urls[arg.value], f"URL 이름 {arg.value!r}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            head = re.split(r"[:/.]", text, maxsplit=1)[0]
            if head not in apps:
                continue
            rest = text[len(head) :]
            if re.fullmatch(r":[a-z_]*", rest):
                yield node.lineno, head, f"URL 이름 {text!r}"
            elif rest.startswith("/") and rest.endswith(".html"):
                yield node.lineno, head, f"템플릿 이름 {text!r}"
            elif re.fullmatch(r"\.[A-Z]\w*", rest):
                yield node.lineno, head, f"모형 이름 {text!r}"


def template_refs(
    path: Path, urls: dict[str, str], libraries: dict[str, str]
) -> Iterator[tuple[int, str, str]]:
    text = path.read_text()
    for tag in TAG.finditer(text):
        kind, rest = tag.group(1), tag.group(2)
        line = text.count("\n", 0, tag.start()) + 1
        if kind == "load":
            for name in rest.split():
                if name in libraries:
                    yield line, libraries[name], f"{{% load {name} %}}"
            continue
        quoted = QUOTED.match(rest)
        if quoted is None:
            continue
        name = quoted.group(1)
        if kind == "url":
            app = name.split(":")[0] if ":" in name else urls.get(name)
        else:
            app = name.split("/")[0]
        if app:
            yield line, app, f"{{% {kind} '{name}' %}}"


def violations(root: Path) -> tuple[list[tuple[str, int, str, str]], list[str]]:
    """거스르는 곳 (파일, 줄, 가리키는 앱, 적힌 것)들과 순서에 없는 앱들."""
    apps = app_dirs(root)
    unknown = [a for a in apps if a not in ORDER]
    rank = {app: n for n, app in enumerate(ORDER)}
    urls = url_names(root)
    libraries = template_libraries(root, apps)
    found = []
    for app in apps:
        if app not in rank:
            continue
        refs = [
            (p, python_refs(ast.parse(p.read_text(), str(p)), urls))
            for p in sources(root, app, "*.py")
        ]
        refs += [(p, template_refs(p, urls, libraries)) for p in sources(root, app, "*.html")]
        for path, each in refs:
            for line, target, what in each:
                target = LABELS.get(target, target)
                if rank.get(target, -1) > rank[app]:
                    found.append((path.relative_to(root).as_posix(), line, target, what))
    return found, unknown


def problems(root: Path, kept: dict[tuple[str, str], str]) -> list[str]:
    found, unknown = violations(root)
    out = [f"{app}/: 순서에 없는 앱 — {Path(__file__).name} 의 ORDER 에 넣는다" for app in unknown]
    out += [
        f"{file}:{line}: {file.split('/')[0]} → {target} 거스름: {what}"
        for file, line, target, what in found
        if (file, what) not in kept
    ]
    seen = {(file, what) for file, _, _, what in found}
    out += [
        f"{file}: 남긴 거스름이 없어졌다 — KEPT 에서 지운다: {what}"
        for file, what in kept
        if (file, what) not in seen
    ]
    return out


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
    found = problems(root, KEPT)
    for line in found:
        print(line)
    if found:
        print(f"앱 방향 검사 실패 {len(found)}건. 순서: {' → '.join(ORDER)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
