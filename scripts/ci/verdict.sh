#!/usr/bin/env bash
# pr-check 잡의 판정. 통과면 종료코드 0. stdout 의 full=true|false 는 통과 표시
# `pr-check-passed-<트리>` 를 올릴 실행인가다(scripts/ci/tested.sh 가 그 표시로 main 의 시험을 건너뛴다).
# 환경변수: EVENT(이벤트 이름), PLAN·LINT·TEST·E2E(잡 결과), SKIP(plan 이 통째로 건너뜀),
# TESTS·E2E_PLAN(plan 이 고른 범위: all|none|<시험 경로 …>). 시험: scripts/ci/verdict_test.sh
set -euo pipefail
fail() { echo "full=false"; echo "실패: $1" >&2; exit 1; }
echo "plan=$PLAN skip=$SKIP lint=$LINT test=$TEST e2e=$E2E" >&2
[ "$PLAN" = success ] || fail "plan 이 끝나지 못했다"
full=false
if [ "$SKIP" = true ]; then
  [ "$LINT $TEST $E2E" = "skipped skipped skipped" ] || fail "건너뛰기로 했는데 돈 잡이 있다"
else
  [ "$LINT" = success ] && [ "$TEST" = success ] || fail "lint·test 는 success 여야 한다"
  # plan 이 건너뛰기로 한 e2e 만 skipped 가 통과다.
  want=success
  [ "$E2E_PLAN" != none ] || want=skipped
  [ "$E2E" = "$want" ] || fail "e2e 는 $want 여야 한다"
  # 시험과 e2e 를 둘 다 전체로 돌린 PR 실행만 표시를 올린다.
  if [ "$EVENT" = pull_request ] && [ "$TESTS" = all ] && [ "$E2E_PLAN" = all ]; then
    full=true
  fi
fi
echo "full=$full"
