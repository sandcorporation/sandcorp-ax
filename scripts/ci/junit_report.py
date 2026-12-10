#!/usr/bin/env python3
"""junit 에서 시험 수와 느린 시험 상위를 Markdown 으로 찍는다(step summary 용). 판정은 하지 않는다.

python3 scripts/ci/junit_report.py junit.xml
"""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TOP = 10


def report(path: Path) -> str:
    if not path.is_file():
        return "junit 이 없다(시험이 시작되지 못했다)."
    cases = list(ET.parse(path).getroot().iter("testcase"))
    failed = sum(any(child.tag in {"failure", "error"} for child in case) for case in cases)
    lines = [f"시험 {len(cases)}개, 실패 {failed}개", "", "| 벽시계(초) | 본문 CPU(초) | 시험 |"]
    lines.append("|---|---|---|")
    for case in sorted(cases, key=lambda c: float(c.get("time", "0")), reverse=True)[:TOP]:
        cpu = next(
            (p.get("value") for p in case.iter("property") if p.get("name") == "cpu_seconds"), "-"
        )
        name = f"{case.get('classname')}::{case.get('name')}".replace("|", "\\|")
        lines.append(f"| {float(case.get('time', '0')):.2f} | {cpu} | {name} |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(report(Path(sys.argv[1])))
