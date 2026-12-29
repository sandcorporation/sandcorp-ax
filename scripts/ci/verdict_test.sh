#!/usr/bin/env bash
# scripts/ci/verdict.sh 시험.
#   bash scripts/ci/verdict_test.sh
set -euo pipefail
verdict="$(cd "$(dirname "$0")" && pwd)/verdict.sh"

pass=0 fail=0
# 이름, 기대(full=true|full=false|실패), 바꿀 환경변수...
check() {
  local name="$1" want="$2" got
  shift 2
  got="$(env EVENT=pull_request PLAN=success SKIP=false LINT=success TEST=success E2E=success \
    TESTS=all E2E_PLAN=all "$@" bash "$verdict" 2>/dev/null)" || got=실패
  if [ "$got" = "$want" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "실패: $name ($got, 기대 $want)"
  fi
}

check '전체를 통과한 PR' full=true
check '시험을 일부만' full=false TESTS=web/tests/test_a.py
check 'e2e 를 일부만' full=false E2E_PLAN=web/tests/test_e2e.py
check '시험 없음' full=false TESTS=none
check 'e2e 없음' full=false E2E_PLAN=none E2E=skipped
check 'main 의 실행은 표시를 안 올림' full=false EVENT=push
check '문서만' full=false SKIP=true LINT=skipped TEST=skipped E2E=skipped
check 'plan 실패' 실패 PLAN=failure
check 'plan 실패는 건너뛰기여도 실패' 실패 PLAN=failure SKIP=true LINT=skipped TEST=skipped E2E=skipped
check '건너뛰기인데 취소된 잡' 실패 SKIP=true LINT=cancelled TEST=skipped E2E=skipped
check 'lint 실패' 실패 LINT=failure
check 'test 가 skipped' 실패 TEST=skipped
check 'test 취소' 실패 TEST=cancelled
check '돌기로 한 e2e 가 skipped' 실패 E2E=skipped
check '일부 e2e 가 skipped' 실패 E2E_PLAN=web/tests/test_e2e.py E2E=skipped
check '돌기로 한 e2e 취소' 실패 E2E=cancelled
check '안 돌기로 한 e2e 가 실패' 실패 E2E_PLAN=none E2E=failure

echo "verdict.sh 시험: 통과 $pass, 실패 $fail"
[ "$fail" = 0 ]
