#!/usr/bin/env bash
# main 의 커밋이 PR 검사에서 이미 전체 시험을 통과한 내용인가 — release 가 다시 돌리지 않으려고 본다.
#   bash scripts/ci/tested.sh <sha>   →  tested=true|false
# 증거: PR 검사의 pr-check 잡은 lint·전체 시험·전체 e2e 가 통과한 PR 실행에서만, 시험한 병합 커밋의 트리를
# 이름에 넣은 artifact `pr-check-passed-<트리>` 를 올린다. sha 의 트리가 같으면 파일이 하나도 다르지 않다.
# artifact 이름은 아무 워크플로나 지을 수 있으므로 만든 실행이 이 저장소 브랜치(포크 아님)의
# pr-check.yml pull_request 실행이고 success 인지 본다. 하나라도 확인 못 하면 false(시험을 돌린다).
# 환경변수: GH_REPO(owner/name), GH_TOKEN(actions·contents 읽기). 시험: scripts/ci/tested_test.sh
set -euo pipefail
[ "$#" = 1 ] || { echo "쓰는 법: tested.sh <커밋 sha>" >&2; exit 2; }
sha="$1"
repo="${GH_REPO:?}"

no() { echo "다시 시험한다: $1" >&2; echo "tested=false"; exit 0; }
api() { gh api "repos/$repo/$1" --jq "$2"; }

tree="$(api "git/commits/$sha" .tree.sha)" || no "커밋 조회 실패"
[ -n "$tree" ] || no "트리를 읽지 못했다"

runs="$(api "actions/artifacts?name=pr-check-passed-$tree&per_page=100" '.artifacts[]
  | select((.expired | not) and .workflow_run.repository_id == .workflow_run.head_repository_id)
  | .workflow_run.id')" || no "증거 조회 실패"

for run in $runs; do
  ok="$(api "actions/runs/$run" 'select((.path | split("@")[0]) == ".github/workflows/pr-check.yml"
    and .event == "pull_request" and .conclusion == "success") | .id')" || no "실행 조회 실패"
  if [ -n "$ok" ]; then
    echo "PR 검사 $run 이 같은 트리($tree)의 전체 시험을 통과했다" >&2
    echo "tested=true"
    exit 0
  fi
done
no "같은 트리($tree)를 통과한 PR 검사가 없다"
