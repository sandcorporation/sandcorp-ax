#!/usr/bin/env bash
# scripts/ci/tested.sh 시험 — 가짜 gh 가 응답 파일에 --jq 를 건다. 네트워크 없음.
#   bash scripts/ci/tested_test.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/gh" <<'SH'
#!/usr/bin/env bash
# gh api <경로> --jq <식>
case "$2" in
  */git/commits/main1) file=commit ;;
  */actions/artifacts\?name=pr-check-passed-t1\&*) file=artifacts ;;
  */actions/runs/7) file=run ;;
  *) exit 1 ;;
esac
jq -r "$4" "$FIXTURES/$file"
SH
chmod +x "$tmp/gh"
export PATH="$tmp:$PATH" FIXTURES="$tmp" GH_REPO=owner/name

reset() {
  echo '{"tree":{"sha":"t1"}}' >"$tmp/commit"
  echo '{"artifacts":[{"expired":false,"workflow_run":{"id":7,"repository_id":1,"head_repository_id":1}}]}' >"$tmp/artifacts"
  echo '{"id":7,"path":".github/workflows/pr-check.yml","event":"pull_request","conclusion":"success"}' >"$tmp/run"
}

pass=0 fail=0
check() {  # 이름, 기대
  local got
  got="$(bash "$here/tested.sh" main1 2>/dev/null)"
  if [ "$got" = "tested=$2" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "실패: $1 ($got, 기대 $2)"
  fi
}
broken() {  # 이름, 응답 파일, sed 식
  reset
  sed -i "$3" "$tmp/$2"
  check "$1" false
}

reset
check '같은 트리의 증거' true
broken '트리가 다름' commit 's/t1/t2/'
broken '증거 없음' artifacts 's/\[.*\]/[]/'
broken '만료된 증거' artifacts 's/false/true/'
broken '포크 실행' artifacts 's/"head_repository_id":1/"head_repository_id":2/'
broken '다른 워크플로' run 's/pr-check.yml/other.yml/'
broken 'PR 아닌 실행' run 's/pull_request/push/'
broken '실패한 실행' run 's/success/failure/'
reset
rm "$tmp/run"
check '조회 실패' false

echo "tested.sh 시험: 통과 $pass, 실패 $fail"
[ "$fail" = 0 ]
