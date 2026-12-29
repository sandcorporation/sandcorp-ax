#!/usr/bin/env bash
# PR 이 문서만 바꿨나, 어느 시험을 돌리나 — base…head 의 바뀐 파일을 본다. 「문서」의 정의는 이 파일에만 둔다.
#   bash scripts/ci/changed.sh <base> <head>   →  docs_only=true|false
#                                                 tests=all|none|<시험 경로 …>   (test 잡)
#                                                 e2e=all|none|<시험 경로 …>     (e2e 잡)
# 고르기는 scripts/ci/affected.py(바뀐 파일에 기대는 시험 파일). 바뀐 파일이 없거나 고르다 실패하면 전체다.
# git 이 실패하면 종료코드가 0 이 아니다. head 가 체크아웃돼 있어야 한다. `uv` 가 필요하다.
set -euo pipefail
[ "$#" = 2 ] || { echo "쓰는 법: changed.sh <base> <head>" >&2; exit 2; }
here="$(cd "$(dirname "$0")" && pwd)"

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

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# --no-renames: 지운 파일과 옮기기 전 경로도 바뀐 것이다.
git diff -z --no-renames --name-only "$1...$2" >"$tmp/changed"
count=0
: >"$tmp/code"
while IFS= read -r -d '' file; do
  count=$((count + 1))
  is_doc "$file" || printf '%s\0' "$file" >>"$tmp/code"
done <"$tmp/changed"

docs_only=false
picked=$'tests=all\ne2e=all'
if [ "$count" != 0 ] && [ ! -s "$tmp/code" ]; then
  docs_only=true
  picked=$'tests=none\ne2e=none'
elif [ "$count" != 0 ]; then
  # 저장소 코드와 같은 파이썬 판이어야 읽는다(러너의 python3 은 더 낡다).
  if found="$(uv run --quiet --no-project --python 3.14 python "$here/affected.py" <"$tmp/code")" &&
    [[ "$found" == tests=*$'\n'e2e=* ]]; then
    picked="$found"
  else
    echo "::warning::시험을 고르지 못해 전체를 돌린다" >&2
  fi
fi
echo "docs_only=$docs_only"
echo "$picked"
