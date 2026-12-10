#!/usr/bin/env python3
"""워크플로의 모든 잡에 `timeout-minutes` 가 있고 10 이하인가.

    python3 scripts/ci/check_timeouts.py [워크플로 폴더]

재사용 워크플로를 부르는 잡(`uses:`)은 한도를 둘 수 없어 넘어간다. 잡을 하나도 못 읽으면 실패다.
"""

import re
import sys
from pathlib import Path

LIMIT = 10


def problems(text: str) -> list[str]:
    body = re.split(r"^jobs:\s*$", text, maxsplit=1, flags=re.M)
    if len(body) != 2:
        return ["jobs 를 읽지 못했다"]
    section = re.split(r"^(?=[^\s#])", body[1], maxsplit=1, flags=re.M)[0]
    jobs = re.split(r"^  ([\w-]+):\s*(?:#.*)?$", section, flags=re.M)[1:]
    if not jobs:
        return ["잡을 하나도 찾지 못했다"]
    found = []
    for name, block in zip(jobs[::2], jobs[1::2], strict=True):
        if re.search(r"^    uses:", block, flags=re.M):
            continue
        limit = re.search(r"^    timeout-minutes:\s*(\S+)", block, flags=re.M)
        if not limit or not limit[1].isdigit() or int(limit[1]) > LIMIT:
            found.append(f"{name}: timeout-minutes 는 {LIMIT} 이하의 정수여야 한다")
    return found


def main(folder: str = ".github/workflows") -> int:
    files = sorted(Path(folder).glob("*.y*ml"))
    found = [f"{path}: {line}" for path in files for line in problems(path.read_text())]
    if not files:
        found = [f"{folder}: 워크플로가 없다"]
    print("\n".join(found) or f"잡 한도 확인: 워크플로 {len(files)}개")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
