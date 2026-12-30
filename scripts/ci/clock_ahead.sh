#!/usr/bin/env bash
# 러너의 시스템 시계를 60일 앞당겨 명령을 돌리고 되돌린다(clock-ahead.yml 전용, #492).
#   bash scripts/ci/clock_ahead.sh run <명령…>   옮기기 → 시각 확인 → 명령 → 되돌리기
#   bash scripts/ci/clock_ahead.sh restore       옮긴 채 남았으면 되돌린다
# libfaketime 은 Chrome 아래에서 쪽 열기가 3초씩 늘어 e2e 가 못 돈다 — 시계 전체를 옮긴다.
# 설치·캐시는 인증서 기한 때문에 부르기 전에 끝낸다.
set -euo pipefail

if [ -z "${GITHUB_ACTIONS:-}" ]; then
  echo "clock_ahead.sh 는 GitHub Actions 러너에서만 돈다 — 시스템 시계를 바꾼다" >&2
  exit 1
fi

days=60
ahead=$((days * 86400))
moved="${RUNNER_TEMP:?}/clock-moved"

restore() {
  [ -f "$moved" ] || return 0
  sudo date -s "-$days days" >/dev/null && rm "$moved" || return 1
  # 시각 동기화를 다시 켠다. 러너 판에 따라 없는 서비스가 있다.
  sudo timedatectl set-ntp true || true
  sudo systemctl start chrony 2>/dev/null || true
  echo "되돌린 시계: $(date -u -Is)"
}

finish() {
  local rc=$?
  if ! restore; then
    echo "::error::시계를 되돌리지 못했다"
    [ "$rc" != 0 ] || rc=1
  fi
  exit "$rc"
}

# 이름과 그쪽이 본 에폭 초. 실제 시각 + 60일에서 5분 안이 아니면 실패다.
check() {
  local name=$1 seen=$2
  if [[ ! $seen =~ ^[0-9]+$ ]] || ((seen < real + ahead || seen > real + ahead + 300)); then
    echo "::error::$name 시계가 ${days}일 뒤가 아니다: '$seen'(실제 $real)"
    exit 1
  fi
  echo "$name: $(date -u -d "@$seen" -Is)"
}

case "${1:-}" in
  restore)
    restore
    ;;
  run)
    shift
    [ $# -gt 0 ] || { echo "돌릴 명령이 없다" >&2; exit 2; }
    export UV_OFFLINE=1 # 옮긴 시계로는 바깥에 붙지 않는다
    real=$(date +%s)
    echo "옮기기 전: $(date -u -Is)"
    trap finish EXIT
    sudo timedatectl set-ntp false || true
    sudo systemctl stop chrony systemd-timesyncd 2>/dev/null || true
    sudo date -s "+$days days" >/dev/null
    touch "$moved"

    check date "$(date +%s)"
    check python "$(uv run --locked python -c 'import time; print(int(time.time()))')"
    check "db now()" "$(docker exec ci-db psql -U ax -d ax -At -c 'select floor(extract(epoch from now()))::bigint')"
    page='data:text/html,<body><script>document.body.textContent="epoch="+Math.floor(Date.now()/1000)</script>'
    dom=$(timeout 60 google-chrome --headless=new --disable-gpu --dump-dom "$page" 2>/dev/null) || true
    [[ $dom =~ epoch=([0-9]+) ]] && seen=${BASH_REMATCH[1]} || seen=""
    check chrome "$seen"

    # 시험 마감(에폭 초)도 같이 민다.
    if [ -n "${TEST_DEADLINE:-}" ]; then export TEST_DEADLINE=$((TEST_DEADLINE + ahead)); fi
    rc=0
    "$@" || rc=$?
    # 도중에 시각 동기화가 시계를 돌려놨으면 초록이어도 아무것도 못 본 것이다.
    if (($(date +%s) < real + ahead)); then
      echo "::error::시험 도중에 시계가 돌아왔다"
      [ "$rc" != 0 ] || rc=1
    fi
    exit "$rc"
    ;;
  *)
    echo "쓰는 법: clock_ahead.sh run <명령…> | restore" >&2
    exit 2
    ;;
esac
