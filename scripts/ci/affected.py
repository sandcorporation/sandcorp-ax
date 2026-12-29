#!/usr/bin/env python3
"""바뀐 파일에 기대는 시험 파일을 고른다 — scripts/ci/changed.sh 가 부른다.

    git diff -z --name-only … | affected.py   →   tests=all|none|<시험 경로 …>   (e2e 아닌 시험)
                                                  e2e=all|none|<시험 경로 …>

저장소 뿌리에서 돈다. 문서는 부르는 쪽이 빼고 준다. 짝을 모르면 전체이고, 오류로 끝나면 부르는 쪽이
전체로 본다. 전체인 까닭은 stderr 에 `전체: <까닭>: <경로>` 로 낸다.

고르는 단위는 시험 파일이다. 시험 파일이 기대는 앱은
- 자기 앱, 그 시험이 import 하는 것, 시험 도우미(testing.py·tests/ 의 도우미·다른 시험 파일)를 거쳐
  닿는 것, 윗 폴더의 앱 conftest 전부, 뿌리 conftest 에서는 늘 도는 부분과 그 시험이 쓰는 픽스처
- import 없이 가리키는 글자: URL 이름·템플릿 이름·모형 이름·점 경로, 화면 주소, `apps.py` 가 등록한
  업무 키, 첫 화면(`.url()` — 등록된 업무의 화면), 경로를 잇는 앱 이름(`/ "orders"`)
에서 시작해 앱 코드가 기대는 앱을 따라간 것이다. 앱 코드의 관계는 check_direction.py 가 읽는 것과
같고, `apps.py` 의 등록은 등록하는 앱이 받는 앱에 기대는 한 방향이다.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import check_direction as direction

SAFE = re.compile(r"[A-Za-z0-9_./-]+")  # 셸에 낱말 하나로 넘길 수 있는 이름
DOTTED = re.compile(r"[a-z_]+(\.[A-Za-z_]\w*)+")
# 저장소의 파일을 훑는 시험(템플릿 전체 검사 등) — 앱 파일이 바뀌면 늘 고른다.
WALKS = re.compile(r"\.(r?glob|walk|iterdir)\(|\bscandir\(")
FROM_ROOT = re.compile(r"\bBASE_DIR\b|\bparents\[|\b__file__\b")
OUTSIDE = frozenset({".github", "scripts"})
ROOT_CONFTEST = "conftest.py"

Graph = Mapping[str, set[str]]
Function = ast.FunctionDef | ast.AsyncFunctionDef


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
    if not SAFE.fullmatch(path):
        return "셸에 넘기지 못할 이름"
    if top(path) in OUTSIDE:
        return "CI"
    if path in ("uv.lock", "pyproject.toml"):
        return "의존성"
    if path == ROOT_CONFTEST:
        return "뿌리 conftest"
    if not folders or top(path) not in tested:
        return "짝 모름"
    if is_test_file(path):
        return None
    if top(path) == "config":
        return "공용 설정"
    if "migrations" in folders:
        return "마이그레이션"
    if top(path) == "web" and "static" in folders:
        return "web 정적 파일"
    test_name = name.endswith("_test.py") or (name.startswith("test_") and name.endswith(".py"))
    if test_name and "tests" not in folders:
        return "짝 모름"  # tests/ 밖의 시험 파일
    return None


def text_of(node: ast.AST) -> str | None:
    """글자 값. f-string 의 끼운 값은 `x` 로 둔다."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(text_of(part) or "x" for part in node.values)
    return None


def imported_modules(node: ast.Import | ast.ImportFrom, path: str) -> set[str]:
    """import 한 모듈 이름(`from a import b` 는 `a` 와 `a.b`)."""
    if isinstance(node, ast.Import):
        return {a.name for a in node.names}
    base = node.module or ""
    if node.level:
        package = path.split("/")[: -node.level]
        base = ".".join([*package, *([base] if base else [])])
    return {base} | {f"{base}.{a.name}" for a in node.names}


def route_pattern(route: str) -> re.Pattern[str]:
    parts = re.split(r"(<[^>]+>)", route)
    return re.compile(
        "".join(
            ".+" if p.startswith("<path:") else "[^/]+" if p.startswith("<") else re.escape(p)
            for p in parts
        )
    )


def path_calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and direction.called(node) == "path" and len(node.args) > 1:
            route = text_of(node.args[0])
            if route is not None:
                yield route, node


@dataclass
class Facts:
    """시험 쪽 코드 조각에서 읽은 것."""

    units: set[str] = field(default_factory=set)  # 바로 기대는 앱
    modules: set[str] = field(default_factory=set)  # import 하거나 점 경로로 부른 모듈
    names: set[str] = field(default_factory=set)  # 요청한 픽스처일 수 있는 이름
    read: set[str] = field(default_factory=set)  # 글자에 적힌 파일 이름
    scans: bool = False

    def add(self, other: Facts) -> None:
        self.units |= other.units
        self.modules |= other.modules
        self.names |= other.names
        self.read |= other.read
        self.scans |= other.scans


class Repo:
    def __init__(self, tracked: Iterable[str], changed: Iterable[str]) -> None:
        self.tracked = set(tracked)
        # 지운 파일도 이름은 남긴다 — 아직 그 이름을 부르는 곳이 있으면 관계다.
        known = self.tracked | set(changed)
        self.units = {
            top(p) for p in known if "/" in p and p.endswith(".py") and top(p) not in OUTSIDE
        }
        self.apps = self.units | set(direction.LABELS)
        self.urls = direction.url_names(Path())
        self.libraries = direction.template_libraries(Path(), self.units)
        for path in known - self.tracked:
            if path.split("/")[1:-1] == ["templatetags"]:
                self.libraries[Path(path).stem] = top(path)
        self.modules = {module_of(p): p for p in known if p.endswith(".py") and is_test_side(p)}
        self.trees: dict[str, ast.Module] = {}
        self.cache: dict[str, Facts] = {}
        self.keys = self._registered_keys()
        self.screens = {unit for _, unit in self.keys}
        self.routes = self._routes()
        self.global_units = self._global_units()
        self.shipped: set[str] = set()  # 앱 코드가 import 하는 시험 도우미(testing.py 따위)
        self.code = self._code_graph()
        self.always, self.fixtures = self._root_conftest()

    def parse(self, path: str) -> ast.Module:
        if path not in self.trees:
            with open(path, "rb") as file:
                self.trees[path] = ast.parse(file.read(), path)
        return self.trees[path]

    def named_units(self, refs: Iterable[tuple[int, str, str]]) -> set[str]:
        return {direction.LABELS.get(name, name) for _, name, _ in refs} & self.units

    # ── 앱 코드에서 뽑는 것 ──

    def _code_graph(self) -> Graph:
        """`graph[가]` 는 가의 코드가 기대는 앱들."""
        graph: defaultdict[str, set[str]] = defaultdict(set)
        for path in self.tracked:
            parts = path.split("/")
            if top(path) not in self.units or is_test_side(path) or "migrations" in parts:
                continue
            if path.endswith(".py"):
                tree = self.parse(path)
                refs = direction.python_refs(tree, self.urls, self.apps)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import | ast.ImportFrom):
                        for module in imported_modules(node, path) & self.modules.keys():
                            self.shipped.add(self.modules[module])
            elif path.endswith(".html") and "templates" in parts:
                refs = direction.template_refs(Path(path), self.urls, self.libraries)
            else:
                continue
            graph[top(path)] |= self.named_units(refs)
        if "config" in self.units:  # 설정·URL 로 모두를 조립한다(글자로 적혀 관계로 읽히지 않는다).
            graph["config"] = set(self.units)
        return graph

    def _registered_keys(self) -> set[tuple[str, str]]:
        """(업무 키, 등록한 앱) — `apps.py` 의 `register(클래스())` 에서 그 클래스의 `key`."""
        keys: set[tuple[str, str]] = set()
        for unit in self.units:
            apps = f"{unit}/apps.py"
            if apps not in self.tracked:
                continue
            tree = self.parse(apps)
            imported = {
                a.asname or a.name: (node.module, a.name)
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module
                for a in node.names
            }
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and direction.called(node) == "register"):
                    continue
                made = node.args[0] if node.args else None
                if not (isinstance(made, ast.Call) and isinstance(made.func, ast.Name)):
                    continue
                module, name = imported.get(made.func.id, ("", ""))
                source = module.replace(".", "/") + ".py"
                if source not in self.tracked:
                    continue
                for klass in self.parse(source).body:
                    if not (isinstance(klass, ast.ClassDef) and klass.name == name):
                        continue
                    for line in klass.body:
                        if (
                            isinstance(line, ast.Assign)
                            and any(isinstance(t, ast.Name) and t.id == "key" for t in line.targets)
                            and (key := text_of(line.value))
                        ):
                            keys.add((key, unit))
        return keys

    def _routes(self) -> list[tuple[re.Pattern[str], set[str]]]:
        """(화면 주소 꼴, 그 주소를 열면 기대는 앱)."""
        found: list[tuple[re.Pattern[str], set[str]]] = []
        prefixes: defaultdict[str, list[str]] = defaultdict(list)
        if "config/urls.py" in self.tracked:
            for route, node in path_calls(self.parse("config/urls.py")):
                view = node.args[1]
                if isinstance(view, ast.Call) and direction.called(view) == "include":
                    if module := view.args and text_of(view.args[0]):
                        prefixes[top_module(module)].append(route)
                    continue
                name = next((text_of(k.value) for k in node.keywords if k.arg == "name"), None)
                if owner := self.urls.get(name or ""):
                    found.append((route_pattern(route), {owner}))
        for unit in self.units - {"config"}:
            if f"{unit}/urls.py" not in self.tracked:
                continue
            for route, _ in path_calls(self.parse(f"{unit}/urls.py")):
                for prefix in prefixes.get(unit, [""]):
                    # 테넌트 뿌리(`t/<slug>/`)는 등록된 업무의 화면이다.
                    root_screen = prefix.startswith("t/<") and not route
                    if prefix + route:
                        owners = {unit} | (self.screens if root_screen else set())
                        found.append((route_pattern(prefix + route), owners))
        return found

    def _global_units(self) -> set[str]:
        """모든 요청에 끼는 앱 — 설정의 미들웨어·context processor."""
        if "config/settings.py" not in self.tracked:
            return set()
        values: list[ast.AST] = []
        for node in ast.walk(self.parse("config/settings.py")):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "MIDDLEWARE" for t in node.targets
            ):
                values.append(node.value)
            elif isinstance(node, ast.Dict):
                values += [
                    value
                    for key, value in zip(node.keys, node.values, strict=True)
                    if key is not None and text_of(key) == "context_processors"
                ]
        texts = (text_of(n) for value in values for n in ast.walk(value))
        return {top_module(t) for t in texts if t} & self.units

    # ── 시험 쪽에서 뽑는 것 ──

    def screen_units(self, text: str) -> set[str]:
        address = re.sub(r"^[a-z]+://[^/]+", "", text)
        address = re.split(r"[?#]", address, maxsplit=1)[0].lstrip("/")
        if not address:
            return set()
        found: set[str] = set()
        for candidate in (address, f"t/x/{address}"):
            for pattern, owners in self.routes:
                if pattern.fullmatch(candidate):
                    found |= owners
        return found

    def read_text(self, text: str, facts: Facts) -> None:
        """글자 하나가 import 없이 가리키는 것."""
        facts.read.add(text.rsplit("/", 1)[-1])
        if DOTTED.fullmatch(text):
            parts = text.split(".")
            facts.units |= {direction.LABELS.get(parts[0], parts[0])} & self.units
            facts.modules |= {".".join(parts[:n]) for n in range(2, len(parts) + 1)}
        segments = re.split(r"[/?&=#]", text)
        facts.units |= {unit for key, unit in self.keys if key in segments}
        if "/" in text:
            facts.units |= self.screen_units(text)

    def facts(self, nodes: Iterable[ast.AST], path: str) -> Facts:
        facts = Facts()
        for root in nodes:
            facts.units |= self.named_units(direction.python_refs(root, self.urls, self.apps))
            # 설명 글(docstring)과 f-string 의 조각은 따로 읽지 않는다.
            skipped = {id(n.value) for n in ast.walk(root) if isinstance(n, ast.Expr)}
            for node in ast.walk(root):
                if isinstance(node, ast.JoinedStr):
                    skipped |= {id(part) for part in node.values}
            for node in ast.walk(root):
                if isinstance(node, ast.Import | ast.ImportFrom):
                    modules = imported_modules(node, path)
                    facts.modules |= modules
                    facts.units |= {top_module(m) for m in modules} & self.units
                elif isinstance(node, ast.arg):
                    facts.names.add(node.arg)
                elif isinstance(node, ast.Call):
                    args = [*node.args, *(k.value for k in node.keywords)]
                    name = direction.called(node)
                    if name in ("usefixtures", "getfixturevalue"):
                        facts.names |= {t for a in args if (t := text_of(a))}
                    elif name == "url" and isinstance(node.func, ast.Attribute):
                        first = text_of(args[0]) if args else ""
                        if first is not None and (not first or first.startswith("?")):
                            facts.units |= self.screens
                elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                    facts.units |= self.units & {text_of(node.left), text_of(node.right)}
                if id(node) not in skipped and (text := text_of(node)) is not None:
                    self.read_text(text, facts)
        return facts

    def file_facts(self, path: str) -> Facts:
        if path not in self.cache:
            tree = self.parse(path)
            found = self.facts([tree], path)
            with open(path, encoding="utf-8") as file:
                text = file.read()
            found.scans = bool(WALKS.search(text) and FROM_ROOT.search(text))
            self.cache[path] = found
        return self.cache[path]

    def _root_conftest(self) -> tuple[Facts, dict[str, Facts]]:
        """뿌리 conftest 를 (모든 시험에 걸리는 부분, 요청해야 걸리는 픽스처마다)로 나눈다."""
        if ROOT_CONFTEST not in self.tracked:
            return Facts(), {}
        defs: dict[str, ast.stmt] = {}
        always: list[ast.stmt] = []
        for node in self.parse(ROOT_CONFTEST).body:
            if isinstance(node, Function | ast.ClassDef):
                defs[node.name] = node
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        defs[target.id] = node
            elif not (isinstance(node, ast.If) and "TYPE_CHECKING" in ast.dump(node.test)):
                always.append(node)

        def reach(names: Iterable[str]) -> list[ast.stmt]:
            queue, seen = list(names), set[str]()
            while queue:
                name = queue.pop()
                if name in seen or name not in defs:
                    continue
                seen.add(name)
                for node in ast.walk(defs[name]):
                    if isinstance(node, ast.Name):
                        queue.append(node.id)
                    elif isinstance(node, ast.arg):
                        queue.append(node.arg)
                    elif (text := text_of(node)) in defs:
                        queue.append(text)
            return [defs[name] for name in sorted(seen)]

        fixtures = {
            name: node
            for name, node in defs.items()
            if isinstance(node, Function)
            and any("fixture" in ast.dump(d) for d in node.decorator_list)
        }
        for name, node in defs.items():
            autouse = name in fixtures and any(
                "autouse" in ast.dump(d) for d in fixtures[name].decorator_list
            )
            if autouse or (name.startswith("pytest_") and isinstance(node, Function)):
                always += reach([name])

        def facts_of(nodes: list[ast.stmt]) -> Facts:
            found = self.facts(nodes, ROOT_CONFTEST)
            found.units.discard("config")  # 시험 DB 설정. config 가 바뀌면 어차피 전체다.
            return found

        return facts_of(always), {name: facts_of(reach([name])) for name in fixtures}

    def reach(self, test: str) -> tuple[Facts, set[str]]:
        """시험 파일 하나가 (거쳐서라도) 닿는 것과, 그 시험 쪽 파일들."""
        total = Facts()
        total.add(self.always)
        files: set[str] = set()
        used: set[str] = set()
        queue = [test] + [
            p
            for p in self.tracked
            if p.endswith("/conftest.py") and test.startswith(p.removesuffix("conftest.py"))
        ]
        queue += [self.modules[m] for m in total.modules if m in self.modules]
        while queue:
            while queue:
                path = queue.pop()
                if path in files:
                    continue
                files.add(path)
                if path in self.tracked:
                    found = self.file_facts(path)
                    total.add(found)
                    queue += [self.modules[m] for m in found.modules if m in self.modules]
            for name in (total.names & self.fixtures.keys()) - used:
                used.add(name)
                total.add(self.fixtures[name])
                queue += [self.modules[m] for m in self.fixtures[name].modules if m in self.modules]
        return total, files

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


def closure(units: set[str], graph: Graph) -> set[str]:
    """그 앱들과, 그 앱들의 코드가 (거쳐서라도) 기대는 앱."""
    found = set(units)
    queue = list(found)
    while queue:
        for unit in graph.get(queue.pop(), set()) - found:
            found.add(unit)
            queue.append(unit)
    return found


@dataclass
class Relations:
    """시험 파일마다 닿는 것. 저장소에서 한 번만 뽑는다."""

    reached: dict[str, tuple[Facts, set[str]]]
    depends: dict[str, set[str]]  # 기대는 앱
    read: set[str]  # 어느 시험이든 읽는 파일 이름


def relations(repo: Repo, tests: list[str]) -> Relations:
    reached = {test: repo.reach(test) for test in tests}
    depends = {
        test: closure({top(test)} | repo.global_units | facts.units, repo.code)
        for test, (facts, _) in reached.items()
    }
    read = set().union(*(facts.read for facts, _ in reached.values()))
    return Relations(reached, depends, read)


def picked_tests(repo: Repo, found: Relations, changed: list[str]) -> set[str]:
    picked: set[str] = set()
    for path in changed:
        *folders, name = path.split("/")
        data = "tests" in folders and not name.endswith(".py")
        for test, (facts, files) in found.reached.items():
            if path in files:
                hit = True
            elif name in ("conftest.py", "__init__.py") and is_test_side(path):
                hit = test.startswith(path.removesuffix(name))
            elif data and name in found.read:  # 시험 자료는 그것을 읽는 시험·도우미의 것이다.
                hit = name in facts.read or facts.scans
            elif is_test_side(path) and not data:
                hit = path in repo.shipped and (top(path) in found.depends[test] or facts.scans)
            else:
                hit = top(path) in found.depends[test] or facts.scans
            if hit:
                picked.add(test)
    return picked


def select(tracked: Iterable[str], changed: list[str]) -> tuple[str, str]:
    """(tests, e2e) — 각각 `all`·`none`·빈칸으로 이은 경로."""
    tracked = set(tracked)
    # 시험이 있는 폴더만 짝을 안다.
    tested = {top(p) for p in tracked.union(changed) if is_test_file(p)}
    reasons = [(why, path) for path in changed if (why := full_reason(path, tested))]
    for why, path in reasons:
        print(f"전체: {why}: {path}", file=sys.stderr)
    if reasons:
        return "all", "all"

    repo = Repo(tracked, changed)
    tests = sorted(p for p in repo.tracked if top(p) in repo.units and is_test_file(p))
    picked = picked_tests(repo, relations(repo, tests), changed)
    kinds = {path: repo.kind(path) for path in tests}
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
