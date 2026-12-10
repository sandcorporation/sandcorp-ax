#!/usr/bin/env bash
# check_public.sh 시험 — 깨끗한 저장소·허용 꼴은 통과하고, 나쁜 꼴 하나만 있어도 파일:줄을 알리며 실패한다.
# 걸린 값은 로그에 다시 찍지 않는다. 이 저장소 자체도 통과해야 한다.
set -uo pipefail
cd "$(dirname "$0")/../.."
script=scripts/ci/check_public.sh
tmp="$(mktemp -d "${TMPDIR:-/tmp}/ax-public.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
FAILS=0
expect() { # 이름 기대코드 명령...
  local name="$1" want="$2"
  shift 2
  "$@" >"$tmp/out" 2>&1
  local rc=$?
  if [ "$rc" = "$want" ]; then echo "ok   $name"; else
    echo "FAIL $name — 종료 $rc (기대 $want)"
    sed 's/^/     /' "$tmp/out"
    FAILS=$((FAILS + 1))
  fi
}

expect '이 저장소는 통과' 0 bash "$script"

repo="$tmp/repo"
git init -q "$repo"
{
  echo 'DB_HOST=127.0.0.1'
  echo 'bind 0.0.0.0:8000'
  echo 'docs 192.0.2.10 198.51.100.7 203.0.113.9'
  echo 'version = "6.0.12.20261206"'
  echo 'version = "1.2.1.0"'
  echo 'brotlicffi-1.2.1.0-cp314-cp314t-win32.whl'
  echo 'url https://app.example.com /home/<사용자>/x'
  echo 'ALLOWED_HOSTS=example.test'
} >"$repo/ok.txt"
git -C "$repo" add ok.txt
expect '허용 꼴은 통과' 0 env ROOT="$repo" bash "$script"

# 나쁜 예는 조각을 이어 만든다(이 파일도 검사에서 빠지지만 값이 통째로 드러나지 않게).
bad=(
  "10.1.2.3"
  "192.168.0.4"
  "db.corp.int""ernal"
  "box.ts""."net
  "gh""p_""abcdefghijklmnopqrstuvwxyz0123"
  "-----BEGIN OPENSSH PRIV""ATE KEY-----"
  "https://discord.com/api/web""hooks/1/x"
  "대""표"
  "대""장"
  "조율""자"
  "/ho""me/alice/src"
  "/Us""ers/alice/src"
  "orca/work""spaces/x"
)
for w in "${bad[@]}"; do
  printf '앞 %s 뒤\n' "$w" >"$repo/bad.txt"
  git -C "$repo" add bad.txt
  expect "나쁜 꼴 실패: ${#w}자" 1 env ROOT="$repo" bash "$script"
  grep -q 'bad.txt:1' "$tmp/out" || {
    echo "FAIL 파일:줄이 없다(${#w}자)"
    FAILS=$((FAILS + 1))
  }
  grep -qF -- "$w" "$tmp/out" && {
    echo "FAIL 값을 로그에 다시 찍었다(${#w}자)"
    FAILS=$((FAILS + 1))
  }
done
git -C "$repo" rm -q -f bad.txt
expect '지우면 다시 통과' 0 env ROOT="$repo" bash "$script"

if [ "$FAILS" != 0 ]; then
  echo "$FAILS 개 실패"
  exit 1
fi
echo "check_public 시험 통과"
