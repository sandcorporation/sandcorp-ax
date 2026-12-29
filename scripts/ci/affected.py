#!/usr/bin/env python3
"""바뀐 파일에 기대는 시험 파일을 고른다 — scripts/ci/changed.sh 가 부른다.

    git diff -z --name-only … | affected.py   →   tests=all|none|<시험 경로 …>   (e2e 아닌 시험)
                                                  e2e=all|none|<시험 경로 …>

저장소 뿌리에서 돈다. 문서는 부르는 쪽이 빼고 준다. 짝을 모르면 전체이고, 오류로 끝나면 부르는 쪽이
전체로 본다. 전체인 까닭은 stderr 에 `전체: <까닭>: <경로>` 로 낸다.

앱(뿌리 아래 파이썬 폴더) 사이의 기대는 관계는 코드에서 뽑는다:
- import(함수 안 포함)
- 다른 앱의 것을 가리키는 글자: "앱.모형"·점 경로, URL 이름, 템플릿 이름, `{% load %}`
- apps.py 가 부르는 것은 등록이다 — 불린 앱도 부른 앱에 기댄다
- config/(공용 설정)·뿌리 conftest.py 가 부르는 앱에는 모든 앱이 기댄다
시험 쪽(tests/·testing.py)의 관계는 그 앱의 시험만 고른다. 앱 코드를 거쳐 번지지 않는다.
"""

import ast
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable

SAFE = re.compile(r"[A-Za-z0-9_./-]+")  # 셸에 낱말 하나로 넘길 수 있는 이름
DOTTED = re.compile(r"[a-z_]+(\.[A-Za-z_]\w*)+")
TAG = re.compile(r"\{%(.*?)%\}", re.DOTALL)
QUOTED = re.compile(r"""["']([^"']+)["']""")
# 저장소 뿌리를 뒤지는 시험(템플릿 전체를 훑는 검사 등) — 앱 코드가 바뀌면 늘 고른다.
SCANS_REPO = re.compile(r"\bBASE_DIR\b|\bparents\[")

Names = defaultdict[str, set[str]]


def top(path: str) -> str:
    return path.split("/", 1)[0]


def is_test_file(path: str) -> bool:
    *folders, name = path.split("/")
    return "tests" in folders and name.startswith("test_") and name.endswith(".py")


def is_test_side(path: str) -> bool:
    *folders, name = path.split("/")
    return "tests" in folders or name in ("testing.py", "conftest.py")


def module_of(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def full_reason(path: str, tested: set[str]) -> str | None:
    """이 파일이 바뀌면 전체를 돌려야 하는 까닭. None 이면 관계로 고른다."""
    *folders, name = path.split("/")
    python = name.endswith(".py")
    if not SAFE.fullmatch(path):
        return "셸에 넘기지 못할 이름"
    if top(path) in (".github", "scripts"):
        return "CI"
    if path in ("uv.lock", "pyproject.toml"):
        return "의존성"
    if name in ("conftest.py", "testing.py") or ("tests" in folders and not is_test_file(path)):
        return "공용 시험 도우미"
    if not folders or top(path) not in tested:
        return "짝 모름"
    if is_test_file(path):
        return None
    if top(path) == "config":
        return "공용 설정"
    if "migrations" in folders:
        return "마이그레이션"
    if name == "apps.py":
        return "등록 지점(apps.py)"
    if name == "urls.py":
        return "URL 경로(urls.py)"
    if python and (name.startswith("test_") or name.endswith("_test.py")):
        return "짝 모름"  # tests/ 밖의 시험 파일
    if python or ("templates" in folders and name.endswith(".html")):
        return None
    return "정적·자료 파일"


class Repo:
    def __init__(self, tracked: Iterable[str], changed: Iterable[str]) -> None:
        self.tracked = set(tracked)
        # 지운 파일도 이름은 남긴다 — 아직 그 이름을 부르는 곳이 있으면 관계다.
        known = self.tracked | set(changed)
        self.units = {
            top(p)
            for p in known
            if "/" in p and p.endswith(".py") and top(p) not in (".github", "scripts")
        }
        self.labels: Names = defaultdict(set, {unit: {unit} for unit in self.units})
        self.templates: Names = defaultdict(set)
        self.libraries: Names = defaultdict(set)
        self.url_namespaces: Names = defaultdict(set)
        self.url_names: Names = defaultdict(set)
        for path in known:
            if top(path) not in self.units:
                continue
            parts = path.split("/")
            if "templates" in parts[:-1]:
                name = "/".join(parts[parts.index("templates") + 1 :])
                self.templates[name].add(top(path))
            elif parts[-2:-1] == ["templatetags"] and path.endswith(".py"):
                self.libraries[parts[-1].removesuffix(".py")].add(top(path))
        for path in self.tracked:
            if top(path) in self.units and path.endswith("/apps.py"):
                self._read_labels(path)
            if top(path) in self.units and path.endswith("/urls.py"):
                self._read_urls(path)

    def parse(self, path: str) -> ast.Module:
        with open(path, "rb") as file:
            return ast.parse(file.read(), path)

    def _read_labels(self, path: str) -> None:
        for node in ast.walk(self.parse(path)):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and any(isinstance(t, ast.Name) and t.id == "label" for t in node.targets)
            ):
                self.labels[str(node.value.value)].add(top(path))

    def _read_urls(self, path: str) -> None:
        tree = self.parse(path)
        imported: dict[str, str] = {}
        namespace = None
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.update({a.asname or a.name: top_module(node.module) for a in node.names})
            elif (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and any(isinstance(t, ast.Name) and t.id == "app_name" for t in node.targets)
            ):
                namespace = str(node.value.value)
        if namespace:
            self.url_namespaces[namespace].add(top(path))
            return
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            names = [k.value for k in node.keywords if k.arg == "name"]
            if not names or not isinstance(names[0], ast.Constant) or len(node.args) < 2:
                continue
            view = node.args[1]
            while isinstance(view, ast.Attribute):
                view = view.value
            owner = imported.get(view.id, top(path)) if isinstance(view, ast.Name) else top(path)
            if owner in self.units:
                self.url_names[str(names[0].value)].add(owner)

    def named_by(self, text: str) -> set[str]:
        """글자 하나가 가리키는 앱."""
        found = self.templates.get(text, set()) | self.url_names.get(text, set())
        namespace, colon, _ = text.partition(":")
        if colon:
            found = found | self.url_namespaces.get(namespace, set())
        if DOTTED.fullmatch(text):
            found = found | self.labels.get(text.split(".", 1)[0], set())
        return found

    def imports(self, path: str, tree: ast.Module) -> set[str]:
        """import 한 모듈 이름(`from a import b` 는 `a` 와 `a.b`)."""
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    package = path.split("/")[: -node.level]
                    base = ".".join([*package, *([base] if base else [])])
                modules.add(base)
                modules.update(f"{base}.{a.name}" for a in node.names)
        return modules

    def refs(self, path: str) -> set[str]:
        """파일 하나가 기대는 앱."""
        found: set[str] = set()
        if path.endswith(".py"):
            tree = self.parse(path)
            found |= {top_module(m) for m in self.imports(path, tree)} & self.units
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    found |= self.named_by(node.value)
        else:
            with open(path, encoding="utf-8") as file:
                text = file.read()
            for tag in TAG.findall(text):
                words = tag.split()
                if words[:1] == ["load"]:
                    for word in words[1:]:
                        found |= self.libraries.get(word, set())
                for quoted in QUOTED.findall(tag):
                    found |= self.named_by(quoted)
        return found

    def graph(self) -> tuple[Names, Names]:
        """(앱 코드의 관계, 시험 쪽의 관계). `관계[가]` 는 가가 기대는 앱들."""
        code: Names = defaultdict(set)
        tests: Names = defaultdict(set)
        shared: set[str] = set()
        shared_tests: set[str] = set()
        for path in self.tracked:
            parts = path.split("/")
            source = path.endswith(".py") or (path.endswith(".html") and "templates" in parts)
            if not source or "migrations" in parts:
                continue
            if path == "conftest.py":
                shared_tests |= self.refs(path)
            elif top(path) not in self.units:
                continue
            elif is_test_side(path):
                tests[top(path)] |= self.refs(path)
            else:
                found = self.refs(path)
                code[top(path)] |= found
                if top(path) == "config":
                    shared |= found
                if parts[-1] == "apps.py":
                    for unit in found:
                        code[unit].add(top(path))
        for unit in self.units:
            code[unit] |= shared
            tests[unit] |= shared_tests
        return code, tests

    def importers(self, changed_tests: Iterable[str]) -> set[str]:
        """바뀐 시험 파일과, 그것을 (거쳐서라도) import 하는 파일."""
        imported_by: Names = defaultdict(set)
        for path in self.tracked:
            if top(path) in self.units and path.endswith(".py") and is_test_side(path):
                for module in self.imports(path, self.parse(path)):
                    imported_by[module].add(path)
        found = set(changed_tests)
        queue = list(found)
        while queue:
            for path in imported_by.get(module_of(queue.pop()), set()) - found:
                found.add(path)
                queue.append(path)
        return found

    def kind(self, path: str) -> tuple[bool, bool]:
        """(e2e 아닌 시험이 있나, e2e 시험이 있나)."""
        tree = self.parse(path)
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
                and has_e2e_mark(node.value)
            ):
                return False, True
        return True, has_e2e_mark(tree)


def top_module(module: str) -> str:
    return module.split(".", 1)[0]


def has_e2e_mark(tree: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Attribute)
        and n.attr == "e2e"
        and isinstance(n.value, ast.Attribute)
        and n.value.attr == "mark"
        for n in ast.walk(tree)
    )


def dependents(changed: set[str], code: Names, tests: Names) -> set[str]:
    """바뀐 앱에 기대는 앱 — 그 기대는 앱까지."""
    affected = set(changed)
    while more := {unit for unit, on in code.items() if on & affected} - affected:
        affected |= more
    return affected | {unit for unit, on in tests.items() if on & affected}


def select(tracked: Iterable[str], changed: list[str]) -> tuple[str, str]:
    """(tests, e2e) — 각각 `all`·`none`·빈칸으로 이은 경로."""
    repo = Repo(tracked, changed)
    # 시험이 있는 폴더만 짝을 안다.
    tested = {top(p) for p in repo.tracked.union(changed) if is_test_file(p)}
    reasons = [(why, path) for path in changed if (why := full_reason(path, tested))]
    for why, path in reasons:
        print(f"전체: {why}: {path}", file=sys.stderr)
    if reasons:
        return "all", "all"

    test_files = {p for p in repo.tracked if top(p) in repo.units and is_test_file(p)}
    changed_tests = {p for p in changed if is_test_file(p)}
    picked = repo.importers(changed_tests) & test_files
    units = {top(p) for p in changed if p not in changed_tests}
    if units:
        affected = dependents(units, *repo.graph())
        for path in test_files:
            with open(path, encoding="utf-8") as file:
                if top(path) in affected or SCANS_REPO.search(file.read()):
                    picked.add(path)

    kinds = {path: repo.kind(path) for path in test_files}
    outputs = []
    for index in (0, 1):
        every = {path for path, has in kinds.items() if has[index]}
        chosen = sorted(every & picked)
        if not chosen:
            outputs.append("none")
        elif len(chosen) == len(every):
            outputs.append("all")
        elif all(SAFE.fullmatch(path) for path in chosen):
            outputs.append(" ".join(chosen))
        else:
            outputs.append("all")
    return outputs[0], outputs[1]


def main() -> None:
    changed = [p for p in sys.stdin.buffer.read().decode().split("\0") if p]
    listed = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True).stdout
    tests, e2e = select([p for p in listed.decode().split("\0") if p], changed)
    print(f"tests={tests}")
    print(f"e2e={e2e}")


if __name__ == "__main__":
    main()
