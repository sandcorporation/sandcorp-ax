"""clock_ahead.sh 는 가짜 명령만 있는 PATH 로 돌린다 — 진짜 sudo 에 닿지 않아 시계가 안 움직인다."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/clock_ahead.sh"
_BASH = shutil.which("bash") or "/bin/bash"
# `$STATE/offset` 이 옮긴 초다. 실제 시각은 1000 으로 고정한다.
_FAKES = {
    "date": """
offset=$(<"$STATE/offset")
case "$*" in
  +%s) echo $((1000 + offset)) ;;
  "-s +60 days") echo 5184000 >"$STATE/offset" ;;
  "-s -60 days") echo 0 >"$STATE/offset" ;;
  *) echo "시각" ;;
esac""",
    "sudo": '"$@"',
    "timedatectl": ":",
    "systemctl": ":",
    "timeout": 'shift; "$@"',
    "uv": 'echo $((1000 + $(<"$STATE/offset")))',
    "docker": 'echo $((1000 + $(<"$STATE/offset")))',
    "google-chrome": 'echo "<body>epoch=$((1000 + $(<"$STATE/offset") - ${CHROME_LAG:-0}))</body>"',
    "suite": 'echo "ran $TEST_DEADLINE"; exit "${SUITE_RC:-0}"',
}


def _run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    for name, body in _FAKES.items():
        fake = tmp_path / name
        fake.write_text(f"#!{_BASH}\n{body}\n")
        fake.chmod(0o755)
    for name in ("rm", "touch"):
        os.symlink(shutil.which(name) or name, tmp_path / name)
    (tmp_path / "offset").write_text("0")
    base = {"PATH": str(tmp_path), "STATE": str(tmp_path), "RUNNER_TEMP": str(tmp_path)}
    return subprocess.run(
        [_BASH, str(_SCRIPT), "run", "suite"],
        env={**base, "TEST_DEADLINE": "1570", **env},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("env", "code", "ran"),
    [
        ({"GITHUB_ACTIONS": "true"}, 0, True),
        ({"GITHUB_ACTIONS": "true", "SUITE_RC": "5"}, 5, True),
        ({"GITHUB_ACTIONS": "true", "CHROME_LAG": "5184000"}, 1, False),
        ({}, 1, False),
    ],
    ids=["통과", "시험 실패", "시계가 안 옮겨짐", "러너 밖"],
)
def test_clock_ahead(tmp_path: Path, env: dict[str, str], code: int, ran: bool) -> None:
    done = _run(tmp_path, **env)
    assert done.returncode == code, done.stdout + done.stderr
    assert ("ran 5185570" in done.stdout) is ran  # 마감도 60일 민다
    assert (tmp_path / "offset").read_text().strip() == "0"  # 늘 되돌린다
    assert not (tmp_path / "clock-moved").exists()
