#!/usr/bin/env bash
# 공개 저장소 검사 — 추적 파일에 공개 저장소에 둘 수 없는 것이 남지 않았는지 git grep 으로 본다.
# 걸리면 파일:줄과 종류만 알리고 실패한다(걸린 값은 로그에 다시 찍지 않는다).
#
# 막는 것은 「꼴」로 적는다 — 실제 호스트·도메인 값은 이 목록에 넣지 않는다.
#   ip     IPv4 주소(루프백 127.*, 0.0.0.0, 문서용 192.0.2.*·198.51.100.*·203.0.113.* 는 허용,
#          네 마디 판 번호 `version = "1.2.1.0"`·`이름-1.2.1.0` 은 주소가 아님)
#   host   내부 호스트 꼴(*.internal·*.lan·*.home.arpa·*.ts.net)
#   token  토큰·키 꼴(GitHub·Slack·AWS·Anthropic·OpenAI 토큰, 개인 키, Discord 웹훅 URL)
#   role   내부 역할 이름
#   path   내부 폴더 경로(/home/<사용자>, /Users/<사용자>, 작업 폴더 이름)
# 예시는 example.com·example.test, 경로는 /home/<사용자> 처럼 꺾쇠로 쓴다.
#
#   bash scripts/ci/check_public.sh          이 저장소를 검사한다
#   ROOT=<git 폴더> bash scripts/ci/check_public.sh   다른 git 저장소를 검사한다(시험용)
set -uo pipefail

root="${ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
# 이 검사와 그 시험은 패턴·나쁜 예를 담으므로 뺀다.
exclude=(':!scripts/ci/check_public.sh' ':!scripts/ci/check_public_test.sh')

octet='(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])'
rules=(
  "ip|(?<![0-9.-])(?<!version = \")(?!127\.|0\.0\.0\.0(?![0-9])|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.)(?:${octet}\.){3}${octet}(?![0-9.])"
  'host|[A-Za-z0-9-]\.(?:internal|lan|home\.arpa|ts\.net)\b'
  'token|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|sk-(?:ant-)?[A-Za-z0-9_-]{20,})|-----BEGIN [A-Z ]*PRIVATE KEY-----|discord(?:app)?\.com/api/webhooks/'
  'role|대표|대장|조율자'
  'path|/home/[a-z_][a-z0-9_.-]*|/Users/[A-Za-z][A-Za-z0-9_.-]*|orca/workspaces|~/workspace/'
)

fail=0
for rule in "${rules[@]}"; do
  kind="${rule%%|*}"
  pattern="${rule#*|}"
  hits="$(git -C "$root" grep -n -I -P -e "$pattern" -- . "${exclude[@]}" 2>/dev/null | cut -d: -f1,2)"
  if [ -n "$hits" ]; then
    echo "✗ $kind:" >&2
    echo "$hits" | sed 's/^/    /' >&2
    fail=1
  fi
done

if [ "$fail" = 1 ]; then
  echo "공개 저장소에 둘 수 없는 것이 남아 있다(파일:줄 — 지우거나 example.com·<사용자> 꼴로 바꾼다)" >&2
  exit 1
fi
echo "✓ 공개 저장소 검사 통과"
