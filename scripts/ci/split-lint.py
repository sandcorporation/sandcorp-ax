#!/usr/bin/env python3
# 판: 8f7ae65
"""워크플로·시험 설정에서 시험 쪼개기(matrix 샤드·동적 matrix·pytest xdist·--shard·병렬 일꾼)를 막는다.

    python3 split-lint.py [저장소 루트 | 워크플로 파일]...     # 기본: 현재 폴더

저장소 루트를 주면 `.github/workflows/*.yml`(·`.yaml`)과 `pyproject.toml`·`pytest.ini`·`setup.cfg`·`tox.ini`·
`requirements*.txt`·`package.json`(scripts·jest)·`playwright|vitest|vite|jest` 설정 파일·`scripts/**/*.sh` 를 본다.
일꾼 수(Playwright `workers`·`--workers`/`-j`, vitest/jest `maxWorkers`·`maxThreads`·`maxForks`)는 1 이어야 한다.
설정이 환경변수로 받으면 기본값이 1 이어야 하고, 워크플로·package.json·스크립트가 1 아닌 값을 넘기면 걸린다.
JS 설정의 예외는 `// allow-split: <까닭>`. 숨김 폴더·`node_modules`·`vendor`·`venv`는 건너뛴다.
package.json 의 예외는 윗줄의 `"//": "# allow-split: <까닭>"`.
예외: 걸린 줄이나 바로 윗줄에 `# allow-split: <까닭>`. 까닭이 비면 실패.
종료 코드: 0 통과 · 1 걸림 · 2 볼 워크플로가 없음.
"""
import json
import os
import re
import sys
from pathlib import Path

RULE = "시험 쪼개기 금지(잡 10분 한도는 시험을 줄여 맞춘다)"

AXIS = re.compile(r"^(?:.*shard.*|(?:split|chunk|group|part)(?:s|[-_]?(?:index|total|id|num|number|count))?)$", re.I)
SHARD_FLAG = re.compile(r"(?<![\w-])--shard(?![\w-])")
NUMPROCESSES = re.compile(r"(?<![\w-])--numprocesses(?![\w-])")
LOAD_XDIST = re.compile(r"(?<![\w-])-p\s*=?\s*['\"]?xdist(?![\w-])")
XDIST_PACKAGE = re.compile(r"(?<![\w])pytest[-_]xdist(?![\w])", re.I)
PYTEST = re.compile(r"(?<![\w-])(?:pytest|py\.test|PYTEST_ADDOPTS)(?![\w-])")
DASH_N = re.compile(r"(?<![\w-])-n(?:\s*=?\s*(?:\d+|auto|logical)(?![\w])|\s*=?\s*['\"]?\$)")
ALLOW = re.compile(r"#\s*allow-split\s*:(.*)$")
ALLOW_JS = re.compile(r"//\s*allow-split\s*:(.*?)(?:\*/.*)?$")
KEY = re.compile(r"""^(\s*(?:-\s+)?)(['"]?)([\w.-]+)\2\s*:(?:\s+(.*))?$""")
ADDOPTS = re.compile(r"""^\s*['"]?addopts['"]?\s*=(.*)$""")
FROM_JSON = re.compile(r"\bfromJSON\s*\(", re.I)
TEST_JOB = re.compile(r"pytest|playwright|vitest|jest|e2e|test|\bchecks?\b|시험", re.I)
CONFIGS = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
SKIP_DIRS = {"node_modules", "vendor", "venv", "__pycache__"}
PLAYWRIGHT_CONFIG = re.compile(r"playwright(?:[.-][\w-]+)?\.config\.(?:ts|js|mjs|cjs)")
UNIT_CONFIG = re.compile(r"(?:(?:vite|vitest|jest)(?:[.-][\w-]+)?\.config\.(?:ts|mts|cts|js|mjs|cjs|json)|vitest\.workspace\.(?:ts|js|mjs))")
JS_SUFFIXES = (".ts", ".mts", ".cts", ".js", ".mjs", ".cjs")
UNIT_KEYS = ("maxWorkers", "maxThreads", "maxForks")
PW_RUN = re.compile(r"(?<![\w-])playwright(?:@[\w.^~-]+)?\s+test(?![\w-])")
UNIT_RUN = re.compile(r"(?<![\w-])(?:vitest|jest)(?![\w-])")
JEST_RUN = re.compile(r"(?<![\w-])jest(?![\w-])")
VALUE = r"""(\$\{\{.*?\}\}|\$\{[^{}]*\}|"[^"]*"|'[^']*'|[^\s"';|&,}]+)"""
PW_FLAG = re.compile(r"(?<![\w-])(--workers(?:\s*=\s*|\s+)|-j\s*=?\s*)" + VALUE)
UNIT_FLAG = re.compile(
    r"(?<![\w-])(--(?:[\w.]*\.)?(?:max-?[Ww]orkers|maxThreads|maxForks)(?:\s*=\s*|\s+))" + VALUE
)
JEST_W = re.compile(r"(?<![\w-])(-w(?:\s*=\s*|\s+)?)(?=[\d$'\"])" + VALUE)
ENV_READ = re.compile(r"""process\.env(?:\.(\w+)|\[\s*['"](\w+)['"]\s*\])""")
FOLDED = re.compile(r"^\s*(?:-\s+)?[\w.-]+\s*:\s*>[-+\d]*\s*$")


def strip_comment(line):
    """따옴표 밖에서 줄 처음이나 공백 뒤의 `#`부터 지운다."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"" and (i == 0 or line[i - 1] in " \t=:[{,("):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def indent_of(line):
    return len(line) - len(line.lstrip(" "))


def commands(code):
    """이어지는 줄(끝의 `\\`, `>` 블록)을 한 명령으로 묶는다. [(줄 번호, 글), ...]의 목록."""
    i = 0
    while i < len(code):
        if FOLDED.match(code[i]):
            base = indent_of(code[i])
            block = []
            j = i + 1
            while j < len(code) and (not code[j].strip() or indent_of(code[j]) > base):
                if code[j].strip():
                    block.append((j + 1, code[j]))
                j += 1
            if block:
                yield block
            i = j
            continue
        group = [(i + 1, code[i])]
        while group[-1][1].rstrip().endswith("\\") and i + 1 < len(code):
            i += 1
            group.append((i + 1, code[i]))
        yield [(n, text.rstrip().rstrip("\\")) for n, text in group]
        i += 1


def command_hits(code):
    for group in commands(code):
        text = ""
        starts = []
        for number, line in group:
            starts.append((len(text), number))
            text += line + " "

        def line_at(offset):
            return [n for start, n in starts if start <= offset][-1]

        for pattern, kind in (
            (SHARD_FLAG, "--shard"),
            (NUMPROCESSES, "--numprocesses"),
            (LOAD_XDIST, "-p xdist"),
            (XDIST_PACKAGE, "pytest-xdist"),
        ):
            for match in pattern.finditer(text):
                yield line_at(match.start()), group[0][0], kind
        # `-n`은 같은 셸 명령에 pytest 가 있을 때만 본다(`head -n 5` 등은 지나간다).
        offset = 0
        for part in re.split(r"(&&|\|\||[;|])", text):
            runner = PYTEST.search(part)
            if runner:
                for match in DASH_N.finditer(part, runner.end()):
                    yield line_at(offset + match.start()), group[0][0], "pytest -n"
            offset += len(part)


def matrix_hits(code):
    for i, line in enumerate(code):
        found = KEY.match(line)
        if not found or found.group(3) != "matrix":
            continue
        base = len(found.group(1))
        value = (found.group(4) or "").strip()
        if value.startswith("{"):
            for key in re.findall(r"""[{,]\s*['"]?([\w.-]+)['"]?\s*:""", value):
                if AXIS.match(key):
                    yield i + 1, i + 1, f"matrix 축 {key}"
            continue
        child = None  # 축 이름의 들여쓰기
        section = None
        for j in range(i + 1, len(code)):
            if not code[j].strip():
                continue
            depth = indent_of(code[j])
            if depth <= base:
                break
            child = depth if child is None else child
            entry = KEY.match(code[j])
            if depth == child and entry:
                section = entry.group(3)
            keys = []
            if depth == child and entry and section not in ("include", "exclude"):
                keys = [section]
            elif section == "include":
                # include 항목의 키(`- shard: 1`, `- {shard: 1}`)도 축이다.
                if entry and section != entry.group(3):
                    keys = [entry.group(3)]
                keys += re.findall(r"""[{,]\s*['"]?([\w.-]+)['"]?\s*:""", code[j])
            for key in keys:
                if AXIS.match(key):
                    yield j + 1, j + 1, f"matrix 축 {key}"


def test_job(code, index):
    """`index` 줄이 든 잡이 시험 잡인가. `jobs:` 밖이면 파일 전체를 본다."""
    start, end = 0, len(code)
    jobs = next((i for i, line in enumerate(code) if re.match(r"jobs\s*:", line)), None)
    if jobs is not None and jobs < index:
        depth = next((indent_of(line) for line in code[jobs + 1:] if line.strip()), 0)
        heads = [i for i in range(jobs + 1, len(code)) if code[i].strip() and indent_of(code[i]) <= depth]
        start = max([i for i in heads if i <= index], default=0)
        end = min([i for i in heads if i > index], default=len(code))
    # 다른 잡을 가리키는 줄(needs: test)은 이 잡이 시험이라는 뜻이 아니다.
    return any(
        TEST_JOB.search(line) for line in code[start:end]
        if not re.match(r"\s*(?:needs|if)\s*:", line)
    )


def dynamic_matrix_hits(code):
    for i, line in enumerate(code):
        found = KEY.match(line)
        if not found or found.group(3) != "matrix":
            continue
        base = len(found.group(1))
        end = i + 1
        while end < len(code) and (not code[end].strip() or indent_of(code[end]) > base):
            end += 1
        for j in range(i, end):
            if FROM_JSON.search(code[j]) and test_job(code, i):
                yield j + 1, j + 1, "동적 matrix(fromJSON)"


def addopts_hits(code):
    """TOML 배열·여러 줄 문자열과 ini 이어 쓰기까지 addopts 값 전체를 본다."""
    for i, line in enumerate(code):
        found = ADDOPTS.match(line)
        if not found:
            continue
        values = [(i + 1, found.group(1))]
        text = found.group(1)
        for j in range(i + 1, len(code)):
            open_value = (
                text.count("[") > text.count("]")
                or text.count('"""') % 2
                or text.count("'''") % 2
            )
            continued = code[j].strip() and indent_of(code[j]) > indent_of(line)
            if not (open_value or continued):
                break
            values.append((j + 1, code[j]))
            text += "\n" + code[j]
        for number, value in values:
            # `["-n", "auto"]` → `-n auto`
            flat = re.sub(r"""["',\[\]]+""", " ", value)
            flat = re.sub(r"\s+", " ", flat).strip()
            following = ""
            if flat.endswith("-n") and number < len(code):
                following = " " + re.sub(r"""["',\s]+""", " ", code[number]).strip()
            if DASH_N.search(flat + following):
                yield number, i + 1, "addopts -n"
            for pattern, kind in ((NUMPROCESSES, "--numprocesses"), (LOAD_XDIST, "-p xdist")):
                if pattern.search(flat + following):
                    yield number, i + 1, kind


def config_hits(code):
    yield from addopts_hits(code)
    for i, line in enumerate(code):
        if XDIST_PACKAGE.search(line):
            yield i + 1, i + 1, "pytest-xdist"
    # tox.ini 의 commands 처럼 설정에 적은 pytest 명령.
    yield from command_hits([line if not ADDOPTS.match(line) else "" for line in code])


def shell_parts(text):
    """(시작 위치, 셸 명령 하나)."""
    offset = 0
    for part in re.split(r"(&&|\|\||[;|])", text):
        yield offset, part
        offset += len(part)


def worker_flags(text, in_test_job=False):
    """(위치, 종류). 한 명령 줄에서 1 이 아닌 일꾼 수를 넘기는 옵션."""
    for offset, part in shell_parts(text):
        found = []
        runner = PW_RUN.search(part)
        if runner:
            found += [("playwright", m) for m in PW_FLAG.finditer(part, runner.end())]
        if UNIT_RUN.search(part) or (in_test_job and not runner):
            found += [("시험", m) for m in UNIT_FLAG.finditer(part)]
        jest = JEST_RUN.search(part)
        if jest:
            found += [("jest", m) for m in JEST_W.finditer(part, jest.end())]
        for tool, match in found:
            if match.group(2).strip("\"'") != "1":
                flag = match.group(1).strip().rstrip("=").strip()
                yield offset + match.start(), f"{tool} 일꾼 {flag} {match.group(2)}"


def worker_hits(code, workflow=False):
    for group in commands(code):
        text = ""
        starts = []
        for number, line in group:
            starts.append((len(text), number))
            text += line + " "
        in_test_job = workflow and test_job(code, group[0][0] - 1)
        for offset, kind in worker_flags(text, in_test_job):
            yield [n for start, n in starts if start <= offset][-1], group[0][0], kind


def env_hits(code, names):
    """설정 파일이 일꾼 수로 읽는 환경변수에 1 이 아닌 값을 넘기는 줄."""
    for name in sorted(names):
        assign = re.compile(
            r"(?<![\w${.-])['\"]?" + re.escape(name) + r"(?:=|['\"]?\s*:\s+)" + VALUE
        )
        for i, line in enumerate(code):
            for match in assign.finditer(line):
                value = match.group(1).strip("\"'\\")
                if value not in ("", "1") and not re.fullmatch(r"\$\{\w+:?-1\}", value):
                    yield i + 1, i + 1, f"일꾼 환경변수 {name}={value}"


def scan_js(text):
    """(주석을 지운 글, 문자열 속까지 지운 글). 길이와 줄 위치는 원문과 같다."""
    code = list(text)
    mask = list(text)
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch in "'\"`":
            j = i + 1
            while j < len(text) and text[j] != ch and (ch == "`" or text[j] != "\n"):
                j += 2 if text[j] == "\\" else 1
            # `'workers': 4` 같은 따옴표 키는 남긴다.
            if not re.fullmatch(r"\w*", text[i + 1:j]):
                for k in range(i + 1, min(j, len(text))):
                    if text[k] != "\n":
                        mask[k] = "_"
            i = j + 1
            continue
        if text.startswith("//", i) or text.startswith("/*", i):
            if text[i + 1] == "/":
                end = text.find("\n", i)
                end = len(text) if end < 0 else end
            else:
                end = text.find("*/", i + 2)
                end = len(text) if end < 0 else end + 2
            for k in range(i, end):
                if text[k] != "\n":
                    code[k] = mask[k] = " "
            i = end
            continue
        i += 1
    return "".join(code), "".join(mask)


def expression_end(mask, start):
    depth = 0
    for i in range(start, len(mask)):
        ch = mask[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if not depth:
                return i
            depth -= 1
        elif not depth and ch in ",;":
            return i
        elif not depth and ch == "\n":
            before = mask[start:i].rstrip()
            after = mask[i:].lstrip()
            if before and before[-1] not in "?:|&+-*/=" and after[:1] not in tuple("?:|&.+"):
                return i
    return len(mask)


def top_level(mask):
    """괄호 밖 글자의 위치."""
    depth = 0
    for i, ch in enumerate(mask):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif not depth:
            yield i


def split_ternary(mask):
    """(`?` 위치, 짝 `:` 위치) 또는 None."""
    question, nested, skip = None, 0, -1
    for i in top_level(mask):
        if i <= skip:
            continue
        if mask[i] == "?":
            if mask[i + 1:i + 2] in ("?", "."):
                skip = i + 1
            elif question is None:
                question = i
            else:
                nested += 1
        elif mask[i] == ":" and question is not None:
            if not nested:
                return question, i
            nested -= 1
    return None


def env_names(expr):
    return {a or b for a, b in ENV_READ.findall(expr)}


def is_one(expr, mask, used, guarded=frozenset()):
    """CI 와 환경변수를 넘기지 않은 곳에서 값이 1 로 정해지는가. 읽는 환경변수 이름은 `used` 에 모은다."""
    lead = len(expr) - len(expr.lstrip())
    expr, mask = expr.strip(), mask[lead:lead + len(expr.strip())]
    expr = re.sub(r"(?:\s+(?:as|satisfies)\s+[\w ]+|!)$", "", expr)
    mask = mask[:len(expr)]
    if expr in ("1", "'1'", '"1"', "`1`"):
        return True

    def part(start, end, extra=frozenset()):
        return is_one(expr[start:end], mask[start:end], used, guarded | extra)

    ternary = split_ternary(mask)
    if ternary:
        question, colon = ternary
        condition = expr[:question].strip()
        names = env_names(condition)
        # `const ci = !!process.env.CI` 처럼 이름에 담은 CI 조건.
        if "CI" in names or f"CI:{condition.lstrip('!').split()[0]}" in guarded:
            negated = re.match(r"!(?!!)", condition) or "!=" in condition or re.search(r"==\s*undefined", condition)
            return part(colon + 1, len(expr)) if negated else part(question + 1, colon)
        used.update(names)
        left = part(question + 1, colon, frozenset(names))
        right = part(colon + 1, len(expr), frozenset(names))
        return left and right
    for operator in ("??", "||"):
        positions = [i for i in top_level(mask) if mask.startswith(operator, i)]
        if positions:
            cut = positions[-1]
            names = env_names(expr[:cut])
            if names:
                used.update(names - {"CI"})
                return part(cut + 2, len(expr))
            return part(0, cut) and part(cut + 2, len(expr))
    wrapped = re.fullmatch(r"(?:(?:Number\.parseInt|Number|parseInt|String)\s*)?\((.*)\)", expr, re.S)
    if wrapped:
        start = wrapped.start(1)
        commas = [i for i in top_level(mask[start:wrapped.end(1)]) if mask[start + i] == ","]
        return part(start, start + commas[0] if commas else wrapped.end(1))
    if expr.startswith("+"):
        return part(1, len(expr))
    read = ENV_READ.fullmatch(expr)
    if read and (read.group(1) or read.group(2)) in guarded:
        return True
    used.update(env_names(expr) - {"CI"})
    return False


def js_hits(text, keys, used):
    """설정 파일의 일꾼 수 키. [(줄, 식 첫 줄, 종류)], 읽는 환경변수는 `used` 에."""
    code, mask = scan_js(text)
    raw = text.splitlines()

    def line_of(offset):
        return text.count("\n", 0, offset) + 1

    ci = frozenset(f"CI:{name}" for name in re.findall(
        r"\b(?:const|let|var)\s+([\w$]+)\s*=\s*(?:!!\s*|Boolean\(\s*)?process\.env\.CI\b(?!\s*\?)", code
    ))
    for key in keys:
        spots = []
        for match in re.finditer(rf"""(?<![\w.$])(['"]?){key}\1\s*:""", mask):
            if not re.search(r"\b(?:const|let|var)\s+$", mask[:match.start()]):
                spots.append((match.start(), match.end(), expression_end(mask, match.end())))
        # `{ workers }` 줄임꼴.
        for match in re.finditer(rf"(?<=[{{,])\s*({key})(?=\s*[,}}])", mask):
            spots.append((match.start(1), match.start(1), match.end(1)))
        for at, start, end in spots:
            # `const workers = ...` 를 가리키는 이름이면 그 식을 본다.
            name = code[start:end].strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", name) and name != "undefined":
                declared = re.search(
                    rf"\b(?:const|let|var)\s+{re.escape(name)}\s*(?::[^=\n]+)?=(?!=)", mask
                )
                if declared:
                    start = declared.end()
                    end = expression_end(mask, start)
            found = set()
            ok = is_one(code[start:end], mask[start:end], found, ci)
            number = line_of(at)
            if any(
                (allowed := ALLOW_JS.search(raw[n - 1])) and allowed.group(1).strip()
                for n in (number, number - 1) if n >= 1
            ):
                continue
            used.update(found - {"CI"})
            if not ok:
                value = " ".join(code[start:end].split()) or name
                yield number, number, f"일꾼 {key}: {value}"


def package_hits(text):
    try:
        data = json.loads(text)
        scripts = data.get("scripts", {})
    except (ValueError, AttributeError):
        yield 1, 1, "package.json 을 읽지 못했다"
        return
    lines = text.splitlines()

    def line_with(name, needle):
        key = re.compile(re.escape(json.dumps(name, ensure_ascii=False)) + r"\s*:")
        return next((n for n, line in enumerate(lines, 1) if key.search(line) and needle in line), 1)

    for name, command in scripts.items():
        if not isinstance(command, str):
            continue
        if SHARD_FLAG.search(command):
            number = line_with(name, "--shard")
            yield number, number, "--shard"
        for _, kind in worker_flags(command):
            number = line_with(name, kind.split()[-2])
            yield number, number, kind
    jest = data.get("jest")
    if isinstance(jest, dict) and str(jest.get("maxWorkers", 1)) != "1":
        number = line_with("maxWorkers", "")
        yield number, number, f"일꾼 maxWorkers: {jest['maxWorkers']}"


def lint(text, name="workflow.yml", env=frozenset(), used=None):
    """[(줄 번호, 메시지)]. `env` 는 설정 파일이 일꾼 수로 읽는 환경변수, `used` 는 그것을 모으는 곳."""
    raw = text.splitlines()
    code = [strip_comment(line) for line in raw]
    used = set() if used is None else used
    allow = ALLOW
    if PLAYWRIGHT_CONFIG.fullmatch(name) or UNIT_CONFIG.fullmatch(name):
        keys = ("workers",) if PLAYWRIGHT_CONFIG.fullmatch(name) else UNIT_KEYS
        allow = ALLOW_JS
        hits = [*js_hits(text, keys, used)]
    elif name == "package.json":
        hits = [*package_hits(text), *env_hits(raw, env)]
        raw = [re.sub(r"""["']\s*,?\s*$""", "", line) for line in raw]
    elif name.endswith(".sh"):
        hits = [*worker_hits(code), *env_hits(code, env)]
    elif name in CONFIGS or name.endswith(".txt"):
        code = ["" if line.lstrip().startswith(";") else line for line in code]
        hits = [*config_hits(code)]
    else:
        hits = [
            *matrix_hits(code), *dynamic_matrix_hits(code), *command_hits(code),
            *worker_hits(code, workflow=True), *env_hits(code, env),
        ]
    problems = {}
    for number, first, kind in hits:
        # 이어지는 명령 안에는 주석을 못 넣으므로 명령 첫 줄의 윗줄도 받는다.
        reasons = [
            found.group(1).strip()
            for n in (number, number - 1, first - 1)
            if n >= 1 and (found := allow.search(raw[n - 1]))
        ]
        if any(reasons):
            continue
        note = " — allow-split 까닭이 비었다" if reasons else ""
        problems.setdefault(number, f"{RULE}: {kind}{note}")
    return sorted(problems.items())


def workflow_files(target):
    folder = target / ".github" / "workflows"
    return sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])


def config_files(root):
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        in_scripts = "scripts" in Path(folder).relative_to(root).parts
        found += [
            Path(folder) / n for n in names
            if n in CONFIGS or n == "package.json" or re.fullmatch(r"requirements.*\.txt", n)
            or PLAYWRIGHT_CONFIG.fullmatch(n) or UNIT_CONFIG.fullmatch(n)
            or (in_scripts and n.endswith(".sh"))
        ]
    return sorted(found)


def main(argv):
    failed = False
    for arg in argv or ["."]:
        target = Path(arg)
        files = [target] if target.is_file() else workflow_files(target)
        if not files:
            print(f"{arg}: 볼 워크플로가 없다", file=sys.stderr)
            return 2
        if not target.is_file():
            files += config_files(target)
        # 설정 파일을 먼저 읽어 일꾼 수 환경변수를 모은 뒤 나머지에서 그 값을 본다.
        env = set()
        results = {}
        for path in sorted(files, key=lambda p: not (
            PLAYWRIGHT_CONFIG.fullmatch(p.name) or UNIT_CONFIG.fullmatch(p.name)
        )):
            results[path] = lint(path.read_text(encoding="utf-8"), path.name, env, env)
        for path in files:
            for number, message in results[path]:
                print(f"{path}:{number}: {message}")
                failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
