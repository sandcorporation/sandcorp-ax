#!/usr/bin/env python3
"""브라우저 시험의 고정 대기를 막는다(파이썬의 sleep·시각은 ruff TID251 이 본다).

설정(config)과 앱 폴더(뿌리 아래 `apps.py` 가 있는 폴더)를 본다.
"""

import re
import sys
from pathlib import Path

FIXED_WAIT = re.compile(r"\bwait_?[fF]or_?[tT]imeout\b")


def folders() -> list[Path]:
    return [Path("config"), *sorted(p.parent for p in Path().glob("*/apps.py"))]


def main() -> int:
    found = [
        f"{path}:{number}: 고정 대기 대신 expect 로 사건을 기다린다"
        for folder in folders()
        for path in sorted(folder.rglob("*"))
        if path.suffix in {".py", ".js", ".ts", ".html"}
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if FIXED_WAIT.search(line)
    ]
    print("\n".join(found) or "고정 대기 없음")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
