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
uses() {  # 시험 경로, 본문 줄...
  local file="$1"; shift
  put "$file" 'def test_it(staff, root):' "$@"
}

for name in web base mid leaf checker above solo scan model linker includer loader render wired plugin \
  registry flowapp low held maker user shipped quiet reader fixt helper; do
  app "$name"
done
e2e base
e2e leaf
e2e above

# base ← mid(함수 안 import) ← leaf. checker 는 시험만 base 를 쓰고, above 는 checker 의 코드를 쓴다.
put base/models.py 'class Thing: pass'
put mid/views.py 'def f():' '    from base import models'
put leaf/views.py 'import mid.views'
put checker/tests/test_checker.py 'from base.models import Thing' 'def test_it(): pass'
put above/views.py 'from checker import views'
put scan/tests/test_scan.py 'from django.conf import settings' 'ROOT = settings.BASE_DIR' \
  'def test_it(): list(ROOT.rglob("*.html"))'
# import 로 안 보이는 관계 — 앱 코드가 base 를 글자로 부른다.
put base/urls.py 'app_name = "base"' 'urlpatterns = []'
put base/templates/base/_part.html '<p></p>'
put base/templatetags/base_tags.py ''
put model/views.py 'field = "base.Thing"'
put linker/templates/linker/a.html "{% url 'base:home' %}"
put includer/templates/includer/a.html '{% include "base/_part.html" %}'
put loader/templates/loader/a.html '{% load base_tags %}'
put render/views.py 'template = "base/_part.html"'

# 등록은 한 방향: plugin 의 apps.py 가 wired 에 꽂으면 plugin 이 wired 에 기댄다.
put plugin/apps.py 'from wired import hooks' 'def ready():' '    hooks.add(1)'
put wired/hooks.py 'def add(x): pass'

# 시험 도우미를 거친 관계 — tests/ 의 도우미, 앱의 testing.py, 앱 conftest.
put helper/tests/kit.py 'from base.models import Thing'
put helper/tests/test_uses.py 'from helper.tests import kit' 'def test_it(): pass'
put maker/testing.py 'from base import models'
put user/tests/test_user.py 'from maker.testing import make' 'def test_it(): pass'
put held/tests/conftest.py 'from base import models'
put shipped/testing.py 'class Fake: pass'
put shipped/views.py 'from shipped import testing'

# 뿌리 conftest: 요청한 시험에만 걸리는 픽스처와 모든 시험에 걸리는 autouse.
put conftest.py \
  'from pathlib import Path' \
  'import pytest' \
  'DRAFTS = Path(__file__).parent / "reader/tests/data/drafts.json"' \
  '@pytest.fixture' \
  'def thing():' \
  '    from base import models' \
  '@pytest.fixture' \
  'def needs_thing(thing): pass' \
  '@pytest.fixture' \
  'def drafts(): return DRAFTS.read_text()' \
  '@pytest.fixture(autouse=True)' \
  'def _quiet():' \
  '    from quiet import views'
put fixt/tests/test_param.py 'def test_it(needs_thing): pass'
put fixt/tests/test_use.py 'import pytest' 'pytestmark = pytest.mark.usefixtures("thing")' 'def test_it(): pass'
put fixt/tests/test_drafts.py 'def test_it(drafts): pass'
# 시험 자료: 뿌리 픽스처가 읽는 것, 도우미가 읽는 것, 읽는 곳이 없는 것.
put reader/tests/data/drafts.json '{}'
put reader/tests/data/rows.json '{}'
put reader/tests/kit.py 'ROWS = "data/rows.json"'
put reader/tests/test_rows.py 'from reader.tests import kit' 'def test_it(): pass'
put solo/tests/data.json '{}'

# import 없이 위 앱(flowapp)에 기대는 아래 앱(low)의 시험.
put config/urls.py \
  'from flowapp import views' \
  'urlpatterns = [' \
  '    path("", include("web.urls")),' \
  '    path("t/<slug:slug>/", include("flowapp.urls")),' \
  '    path("ops/<slug:slug>/", views.ops, name="ops_screen"),' \
  ']'
put web/urls.py 'urlpatterns = [path("", home)]'
put flowapp/urls.py 'urlpatterns = [path("", home), path("dispatch/<int:pk>/", one)]'
put flowapp/flow.py 'class Flow:' '    key = "zz"'
put flowapp/apps.py 'from flowapp.flow import Flow' 'from registry import flows' \
  'def ready():' '    flows.register(Flow())'
uses low/tests/test_key.py '    assert staff.flow == "zz"'
uses low/tests/test_keypath.py '    staff.get(staff.url("w/zz/"))'
uses low/tests/test_path.py '    staff.get(f"/t/{root}/dispatch/3/?q=1")'
uses low/tests/test_root.py '    staff.get(staff.url())'
uses low/tests/test_query.py '    staff.get(staff.url(f"?m={root}"))'
uses low/tests/test_operand.py '    open(root / "flowapp" / "x")'
uses low/tests/test_urlname.py '    reverse("ops_screen")'
uses low/tests/test_urlpath.py '    staff.get("https://example.test/ops/alpha/")'
uses low/tests/test_low.py '    """설명 글의 zz 는 관계가 아니다."""' '    staff.get(staff.url("nothing/"))'

put config/settings.py 'MIDDLEWARE = ["web.views.Middleware"]'
put config/tests/test_settings.py 'def test_it(): pass'
# 시험이 다른 시험 파일을 import 한다.
put solo/tests/test_more.py 'from solo.tests import test_solo' 'def test_it(): pass'
put mid/migrations/0001_initial.py ''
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
    echo '' >>"$file"
  done
  run
}
run() {
  git add -A
  git commit -q --allow-empty -m change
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
sorted() { tr ' ' '\n' <<<"$*" | sed '/^$/d' | LC_ALL=C sort | paste -sd' '; }
t() {  # 앱 이름들 → 그 앱의 test_<앱>.py
  local name files=()
  for name in "$@"; do files+=("$name/tests/test_$name.py"); done
  sorted "${files[@]}"
}
# 조립 시험(config)은 어느 앱이 바뀌어도 고른다.
with() { sorted config/tests/test_settings.py "$@"; }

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

# 기대는 앱까지
solo_all="$(with "$(t scan solo)" solo/tests/test_more.py)"
picks '아무도 안 기대는 앱' "$solo_all" solo/views.py
is 'e2e 가 없는 범위' e2e none
# mid(함수 안 import)·leaf(기대는 앱의 기대는 앱)·checker(시험의 import)·글자로 부르는 앱들, 그리고
# 도우미(kit·testing.py·앱 conftest·뿌리 픽스처)를 거친 시험 파일만. helper·maker·fixt 의 다른 시험은 아니다.
# above 는 checker 의 코드만 쓰므로 checker 시험의 import 가 번지지 않는다.
based="$(with "$(t base mid leaf checker scan model linker includer loader render held)" \
  helper/tests/test_uses.py user/tests/test_user.py fixt/tests/test_param.py fixt/tests/test_use.py)"
picks '기대는 앱까지·도우미를 거친 관계' "$based" base/models.py
is '기대는 앱의 e2e' e2e 'base/tests/test_e2e_base.py leaf/tests/test_e2e_leaf.py'
picks '시험만 기대는 앱의 코드' "$(with "$(t above checker scan)")" checker/views.py
picks '함수 안 import' "$(with "$(t mid leaf scan)")" mid/views.py
git checkout -q --detach "$base"
git rm -q base/templates/base/_part.html base/templatetags/base_tags.py
run
is '지운 템플릿·태그를 아직 부르는 앱' tests "$based"

# 등록은 한 방향
picks '등록하는 앱은 받는 앱에 기대지 않게 한다' "$(with "$(t plugin scan)")" plugin/views.py
picks '받는 앱이 바뀌면 등록한 앱까지' "$(with "$(t wired plugin scan)")" wired/views.py

# import 없이 위 앱에 기대는 시험
marked=""
for name in key keypath path root query operand urlname urlpath; do marked+=" low/tests/test_$name.py"; done
picks '업무 키·화면 주소·첫 화면·경로·URL 이름' "$(with "$(t flowapp scan)" "$marked")" flowapp/views.py

# 앱 안의 정적·자료 파일은 그 앱이 바뀐 것
picks '앱 정적 파일' "$solo_all" solo/static/app.js
picks '앱 자료 파일' "$solo_all" solo/evals/cases.json
picks '읽는 곳 없는 시험 자료' "$solo_all" solo/tests/data.json
picks '뿌리 픽스처가 읽는 자료' "$(sorted fixt/tests/test_drafts.py "$(t scan)")" reader/tests/data/drafts.json
picks '도우미가 읽는 자료' "$(sorted reader/tests/test_rows.py "$(t scan)")" reader/tests/data/rows.json

# 시험 쪽 파일
picks '시험 파일' "$(t leaf)" leaf/tests/test_leaf.py
is '시험 파일만' e2e none
picks '다른 시험이 import 하는 시험' "solo/tests/test_more.py solo/tests/test_solo.py" solo/tests/test_solo.py
picks 'e2e 파일만' none leaf/tests/test_e2e_leaf.py
is 'e2e 파일만' e2e leaf/tests/test_e2e_leaf.py
picks '도우미' helper/tests/test_uses.py helper/tests/kit.py
picks '앱 코드가 안 쓰는 testing.py' user/tests/test_user.py maker/testing.py
picks '앱 conftest 는 그 폴더 전부' held/tests/test_held.py held/tests/conftest.py
picks '앱 코드도 쓰는 testing.py' "$(with "$(t scan shipped)")" shipped/testing.py

# 늘 걸리는 것
full_pick() { commit "${@:2}"; is "$1" tests all; }
full_pick 'autouse 픽스처가 쓰는 앱' quiet/views.py
full_pick '모든 요청에 끼는 앱' web/views.py

# 전체를 돌리는 때
full '마이그레이션' mid/migrations/0001_initial.py
full '새 마이그레이션' solo/migrations/0002_more.py
full '문서+마이그레이션' README.md mid/migrations/0001_initial.py
full 'web 정적 파일' web/static/app.css
full '짝을 모르는 뿌리 파일' Makefile
full '짝을 모르는 폴더' deploy/deploy.sh
full '시험 없는 폴더' tools/x.py
full '시험 없는 새 앱' fresh/apps.py fresh/views.py
full 'tests 밖 시험' solo/test_stray.py
full '의존성' uv.lock
full 'pyproject' pyproject.toml
full '공용 설정' config/settings.py
full '뿌리 conftest' conftest.py
full '워크플로' .github/workflows/pr-check.yml
full 'CI 스크립트' scripts/ci/x.sh
full '이상한 이름' 'solo/tests/test_a b.py'

# 지운 파일·옮긴 파일은 옛 경로도 바뀐 것이다.
git checkout -q --detach "$base"
git rm -q solo/tests/test_solo.py
run
is '지운 시험을 import 하는 시험' tests solo/tests/test_more.py
git checkout -q --detach "$base"
git rm -q helper/tests/kit.py
run
is '지운 도우미를 import 하는 시험' tests helper/tests/test_uses.py
git checkout -q --detach "$base"
git rm -q mid/migrations/0001_initial.py
run
is '지운 마이그레이션' tests all
git checkout -q --detach "$base"
mkdir -p docs
git mv solo/views.py docs/views.py
run
is '코드를 docs/ 로 옮김' docs_only false
is '코드를 docs/ 로 옮김' tests "$solo_all"

# 고른 것이 전부면 all — 그 실행은 통과 표시를 올릴 수 있다.
git checkout -q --detach "$base"
for name in */apps.py; do echo '' >>"${name%/apps.py}/views.py"; done
echo '' >>config/tests/test_settings.py
run
is '전부 닿음' tests all
is '전부 닿음' e2e all

# 고르다 실패하면 전체
git checkout -q --detach "$base"
echo 'def (' >>mid/views.py
run
is '읽지 못하는 코드' tests all
is '읽지 못하는 코드' e2e all

# base 가 앞서 나가도 PR 이 바꾼 것만 본다.
git checkout -q --detach "$base"
echo '' >>solo/views.py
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
