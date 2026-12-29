#!/usr/bin/env bash
# scripts/ci/changed.sh(고르기는 affected.py) 시험 — 임시 로컬 저장소. `uv` 가 필요하다.
#   bash scripts/ci/changed_test.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
changed="$here/changed.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
export GIT_CONFIG_GLOBAL=/dev/null
git init -q -b main "$tmp"
cd "$tmp"

put() {  # 경로, 내용 줄...
  local file="$1"; shift
  mkdir -p "$(dirname "$file")"
  printf '%s\n' "$@" >"$file"
}
app() {  # 이름 — apps.py 와 views.py 와 시험 하나
  put "$1/apps.py" 'name = 1'
  put "$1/__init__.py" ''
  put "$1/views.py" ''
  put "$1/tests/test_$1.py" 'def test_it(): pass'
}
e2e() { put "$1/tests/test_e2e_$1.py" 'import pytest' 'pytestmark = [pytest.mark.e2e]' 'def test_it(): pass'; }

# base ← mid(함수 안 import) ← leaf. checker 는 시험만 base 를 쓰고, above 는 checker 의 코드를 쓴다.
for name in base mid leaf checker above solo scan model linker includer loader render wired plugin; do
  app "$name"
done
e2e base
e2e leaf
e2e above
put base/models.py 'class Thing: pass'
put mid/views.py 'def f():' '    from base import models'
put leaf/views.py 'import mid.views'
put checker/tests/test_checker.py 'from base.models import Thing' 'def test_it(): pass'
put above/views.py 'from checker import views'
put scan/tests/test_scan.py 'from django.conf import settings' 'ROOT = settings.BASE_DIR' 'def test_it(): pass'
# import 로 안 보이는 관계 — base 를 글자로 부른다.
put base/urls.py 'app_name = "base"' 'urlpatterns = []'
put base/templates/base/_part.html '<p></p>'
put base/templatetags/base_tags.py ''
put model/views.py 'field = "base.Thing"'
put linker/templates/linker/a.html "{% url 'base:home' %}"
put includer/templates/includer/a.html '{% include "base/_part.html" %}'
put loader/templates/loader/a.html '{% load base_tags %}'
put render/views.py 'template = "base/_part.html"'
# 등록: plugin 의 apps.py 가 wired 를 부르면 wired 가 plugin 에 기댄다.
put plugin/apps.py 'def ready():' '    from wired import views'
put config/settings.py 'PATH = "wired.views.hook"'
put config/tests/test_settings.py 'def test_it(): pass'
# 시험이 다른 시험 파일을 import 한다.
put solo/tests/test_more.py 'from solo.tests import test_solo' 'def test_it(): pass'
put solo/tests/data.json '{}'
put mid/migrations/0001_initial.py ''
put conftest.py ''
put README.md 'x'
git add -A
git commit -q -m base
base=$(git rev-parse HEAD)

pass=0 fail=0
ok() { pass=$((pass + 1)); }
no() { fail=$((fail + 1)); echo "실패: $1"; }
is() {  # 이름, 키, 기대 — $out 을 본다
  local got
  got="$(sed -n "s/^$2=//p" <<<"$out")"
  if [ "$got" = "$3" ]; then ok; else no "$1 ($2=$got, 기대 $3)"; fi
}
commit() {  # 바꿀 파일... — base 위에 한 줄씩 덧붙인 커밋을 만들고 changed.sh 를 돌린다
  local file
  git checkout -q --detach "$base"
  for file in "$@"; do
    mkdir -p "$(dirname "$file")"
    echo changed >>"$file"
  done
  run
}
run() {
  git add -A
  git commit -q -m change
  out="$(bash "$changed" "$base" HEAD 2>"$tmp/.git/stderr")"
}
full() {  # 이름, 바꿀 파일...
  local name="$1"; shift
  commit "$@"
  is "$name" tests all
  is "$name" e2e all
}
picks() {  # 이름, 고를 시험 경로(e2e 아님; 빈칸으로), 바꿀 파일...
  local name="$1" want="$2"; shift 2
  commit "$@"
  is "$name" tests "$want"
}
sorted() { tr ' ' '\n' <<<"$*" | LC_ALL=C sort | paste -sd' '; }
t() {  # 앱 이름들 → 그 앱의 e2e 아닌 시험 파일
  local name files=()
  for name in "$@"; do files+=("$name/tests/test_$name.py"); done
  sorted "${files[@]}"
}

# 문서
commit README.md CLAUDE.md docs/guide.md docs/images/a.png docs/안내.md
is '문서만' docs_only true
is '문서만' tests none
is '문서만' e2e none
commit README.md solo/views.py
is '문서+코드' docs_only false
commit solo/templates/solo/notes.md
is '앱 안 md' docs_only false
commit config/notes.md
is '설정 안 md' docs_only false
git checkout -q --detach "$base"
out="$(bash "$changed" HEAD HEAD)"
is '바뀐 파일 없음' docs_only false
is '바뀐 파일 없음' tests all

# 앱 코드: 기대는 앱까지
picks '아무도 안 기대는 앱' "$(sorted "$(t scan solo)" solo/tests/test_more.py)" solo/views.py
is 'e2e 가 없는 범위' e2e none
# mid(함수 안 import)·leaf(기대는 앱의 기대는 앱)·checker(시험의 import), 글자로 부르는 앱들.
# above 는 checker 의 코드만 쓰므로 checker 시험의 import 가 번지지 않는다.
readers='model linker includer loader render'
# shellcheck disable=SC2086 # 낱말로 나눠 넘긴다
based="$(t base mid leaf checker scan $readers)"
picks '기대는 앱까지' "$based" base/models.py
is '기대는 앱의 e2e' e2e 'base/tests/test_e2e_base.py leaf/tests/test_e2e_leaf.py'
picks '시험만 기대는 앱의 코드' "$(t above checker scan)" checker/views.py
picks '함수 안 import' "$(t mid leaf scan)" mid/views.py
picks '지운 템플릿을 아직 부르는 앱' "$based" base/templates/base/_part.html
git checkout -q --detach "$base"
git rm -q base/templates/base/_part.html base/templatetags/base_tags.py
run
is '지운 템플릿·태그' tests "$based"
# plugin.apps 가 부른 wired 는 plugin 에 기댄다. 공용 설정이 부르는 wired 에는 모두가 기댄다.
full '공용 설정이 부르는 앱' wired/views.py
git checkout -q --detach "$base"
git rm -q config/settings.py
git commit -q -m no-settings
with_settings="$base"
base=$(git rev-parse HEAD)
picks '등록한 앱' "$(t plugin wired scan)" plugin/views.py
base="$with_settings"

# 전체를 돌리는 때
full '마이그레이션' mid/migrations/0001_initial.py
full '새 마이그레이션' solo/migrations/0002_more.py
full '짝을 모르는 뿌리 파일' Makefile
full '짝을 모르는 폴더' deploy/deploy.sh
full '앱 안 자료 파일' solo/evals/cases.json
full '정적 파일' solo/static/app.js
full '시험 없는 폴더' tools/x.py
full '시험 없는 새 앱' fresh/apps.py fresh/views.py
full 'tests 밖 시험' solo/test_stray.py
full '의존성' uv.lock
full 'pyproject' pyproject.toml
full '공용 설정' config/settings.py
full '뿌리 conftest' conftest.py
full '앱 conftest' solo/tests/conftest.py
full '시험 도우미' solo/tests/helpers.py
full '시험 자료' solo/tests/data.json
full 'testing.py' base/testing.py
full '워크플로' .github/workflows/pr-check.yml
full 'CI 스크립트' scripts/ci/x.sh
full 'apps.py' solo/apps.py
full 'urls.py' base/urls.py
full '이상한 이름' 'solo/tests/test_a b.py'
full '문서+마이그레이션' README.md mid/migrations/0001_initial.py

# 시험 파일만
picks '시험 파일' "$(t leaf)" leaf/tests/test_leaf.py
is '시험 파일만' e2e none
picks '다른 시험이 import 하는 시험' "solo/tests/test_more.py solo/tests/test_solo.py" solo/tests/test_solo.py
picks 'e2e 파일만' none leaf/tests/test_e2e_leaf.py
is 'e2e 파일만' e2e leaf/tests/test_e2e_leaf.py

# 지운 파일·옮긴 파일은 옛 경로도 바뀐 것이다.
git checkout -q --detach "$base"
git rm -q solo/tests/test_solo.py
run
is '지운 시험을 import 하는 시험' tests solo/tests/test_more.py
git checkout -q --detach "$base"
git rm -q mid/migrations/0001_initial.py
run
is '지운 마이그레이션' tests all
git checkout -q --detach "$base"
mkdir docs
git mv solo/views.py docs/views.py
run
is '코드를 docs/ 로 옮김' docs_only false
is '코드를 docs/ 로 옮김' tests "$(sorted "$(t scan solo)" solo/tests/test_more.py)"

# 고른 것이 전부면 all — 그 실행은 통과 표시를 올릴 수 있다.
git checkout -q --detach "$base"
for name in */apps.py; do echo changed >>"${name%/apps.py}/views.py"; done
echo changed >>config/tests/test_settings.py
run
is '전부 닿음' tests all
is '전부 닿음' e2e all

# 고르다 실패하면 전체
git checkout -q --detach "$base"
echo 'def (' >>mid/views.py
echo changed >>solo/views.py
run
is '읽지 못하는 코드' tests all
is '읽지 못하는 코드' e2e all

# base 가 앞서 나가도 PR 이 바꾼 것만 본다.
git checkout -q --detach "$base"
echo changed >>solo/views.py
git commit -q -am ahead
ahead=$(git rev-parse HEAD)
git checkout -q --detach "$base"
echo doc >>README.md
git commit -q -am doc
out="$(bash "$changed" "$ahead" HEAD)"
is '앞선 base' docs_only true

if bash "$changed" 0000000000000000000000000000000000000000 HEAD >/dev/null 2>&1; then
  no '없는 base 는 실패해야 한다'
else
  ok
fi

echo "changed.sh 시험: 통과 $pass, 실패 $fail"
[ "$fail" = 0 ]
