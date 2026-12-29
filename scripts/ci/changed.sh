#!/usr/bin/env bash
# PR 이 문서만 바꿨나 — base…head 의 바뀐 파일을 본다. 「문서」의 정의는 이 파일에만 둔다.
#   bash scripts/ci/changed.sh <base> <head>   →  docs_only=true|false
#                                                 tests=all|none|<시험 경로 …>   (초안 PR 이 돌릴 시험)
# 바뀐 파일이 없으면 false(전체). git 이 실패하면 종료코드가 0 이 아니다. head 가 체크아웃돼 있어야 한다.
# 앱은 뿌리 아래 `apps.py` 가 있는 폴더, 시험은 그 앱의 `tests/` 에 있다.
set -euo pipefail
[ "$#" = 2 ] || { echo "쓰는 법: changed.sh <base> <head>" >&2; exit 2; }

top() { printf '%s\n' "${1%%/*}"; }
is_app() { [[ "$1" == */* ]] && [ -f "$(top "$1")/apps.py" ]; }

is_doc() {
  # 앱·설정 폴더 안의 것은 이미지에 들어가거나 시험이 읽는다.
  if is_app "$1"; then return 1; fi
  case "$1" in
    config/*) return 1 ;;
    *.md | docs/*) return 0 ;;
    *) return 1 ;;
  esac
}

# 파일 하나가 부르는 시험. 짝을 모르면 all.
tests_of() {
  # 셸에 낱말 하나로 넘기지 못할 이름은 all.
  [[ "$1" =~ ^[A-Za-z0-9_./-]+$ ]] || { echo all; return; }
  case "$1" in
    # 워크플로·CI 스크립트는 lint 잡의 셸 시험과 설정 시험이 본다.
    .github/* | scripts/ci/*) echo config/tests ;;
    */tests/test_*.py) [ ! -f "$1" ] || echo "$1" ;;
    # 공용 시험 도우미·마이그레이션은 전체.
    */tests/* | */migrations/*) echo all ;;
    *)
      if is_app "$1"; then
        if [ -d "$(top "$1")/tests" ]; then echo "$(top "$1")/tests"; else echo all; fi
      else
        is_doc "$1" || echo all
      fi
      ;;
  esac
}

# --no-renames: 코드를 docs/ 로 옮긴 것은 지운 쪽 경로도 봐야 한다.
files="$(git -c core.quotepath=false diff --no-renames --name-only "$1...$2")"
docs_only=false
if [ -n "$files" ]; then
  docs_only=true
  while IFS= read -r file; do
    is_doc "$file" || docs_only=false
  done <<<"$files"
fi
echo "docs_only=$docs_only"

tests=all
if [ -n "$files" ]; then
  picked="$(while IFS= read -r file; do tests_of "$file"; done <<<"$files" | tr ' ' '\n' | sed '/^$/d' | sort -u)"
  case $'\n'"$picked"$'\n' in
    *$'\n'all$'\n'*) ;;
    $'\n\n') tests=none ;;
    *) tests="${picked//$'\n'/ }" ;;
  esac
fi
echo "tests=$tests"
