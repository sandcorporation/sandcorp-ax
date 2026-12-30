# sandcorp-ax

AX 서비스(업무 AI 전환, 멀티테넌트). Django + PostgreSQL + `sandcorp-kit`(`core` multi·`audit`·`perm`·`auth`·`usage`·`storage`). 명세 #1.

## 구조

- Django 프로젝트 `config/`, 앱은 저장소 뿌리 아래 폴더(`apps.py` 가 있는 폴더). 시험은 앱 폴더 옆 `<앱>/tests/`, 설정·배포 시험은 `config/tests/`.
- 키트 HTTP 는 django-ninja(`config/urls.py` 의 `api`). 헬스는 키트 `/healthz`·`/readyz`.
- 오류 화면 handler403·404·500 은 `config/urls.py` 에 있다. 검토용 URL 은 다른 모듈에서 `from config.urls import *` 뒤 `urlpatterns += [...]` 로만 더한다.

## 명령

- `make check` — lint·CI 규칙·typecheck·시험(PR 검사와 같은 묶음). `make db` 로 로컬 PostgreSQL 을 띄워 시험 DB 템플릿을 만들고 `make down` 으로 내린다.
- `uv run pytest -q <앱>/tests/<파일>` — 바꾼 부분만(먼저 `make db`. 접속 변수는 붙이지 않아도 된다).
- `uv run pytest -q -m e2e` — 브라우저 스모크(설치된 Chrome, `channel="chrome"`).
- 시험 묶음 전체는 PR 검사(Actions `pr-check`)에 맡긴다.

## 시험

- 시험 하나의 본문 CPU 한도 `TEST_CPU_LIMIT`(기본 1.0초, CI 1.5). 넘으면 한도를 올리지 않고 원인을 줄인다. 훅 확인: `TEST_CPU_LIMIT=0.001 uv run pytest <시험 하나>` 가 실패해야 한다.
- 시험 DB 는 마이그레이션 적용본 템플릿 DB 를 복제한다. 로컬은 `make db` 가 만들고(`config/test_db_template.py`), CI 는 `pgtpl-<해시>` 캐시를 되살려 `TEST_DB_TEMPLATE` 로 준다. 해시 재료를 바꾸면 그 모듈과 workflow 의 캐시 키를 함께 고친다. `--reuse-db`·`--no-migrations` 는 쓰지 않는다.
- 시험에서만 `MD5PasswordHasher`(`config/settings_test.py`), 운영 해시는 `config/tests/test_deploy.py` 가 지킨다.
- e2e(`@pytest.mark.e2e`)는 시험 하나 3초, 재시도 없음, 실패 때만 추적 파일(`test-results/`).
- 고정 대기 금지 — 시각은 `FixedClock`, 기다림은 사건(`expect`). 시험은 바깥 네트워크에 나가지 않는다.
- PR 검사 잡은 `timeout-minutes: 10`(멈춘 잡만 끊는 안전선). matrix·샤드·xdist 로 맞추지 않는다.
- 새 시험은 test-speed-budget 스킬 「시험 짜는 법」을 따른다: 단위는 DB·네트워크·sleep 없이, DB 는 꼭 필요한 시험만, e2e 는 핵심 흐름만.
- 예문마다 시험을 더하지 않는다. 새로 틀린 글은 평가 묶음(`orders/evals/`)이나 단어지도에 넣는다.
- 프롬프트나 대조를 고칠 때 holdout.json 을 열지 않는다.

## CI·배포

- PR → `pr-check`(plan → lint·test·e2e → 판정 잡 `pr-check`, main 으로 가는 PR 만) → 병합 → `release`(검사 ∥ 이미지 amd64·arm64 → `production` fast-forward) → Jenkins 가 `production` push 로 배포(`Jenkinsfile` + `deploy/deploy.sh`, compose 는 `docker-compose.prod.yml`).
- 문서만 바꾼 PR 은 무거운 잡을 건너뛴다(`scripts/ci/changed.sh`). PR 검사가 전체를 통과한 트리는 release 가 다시 시험하지 않는다(`scripts/ci/tested.sh`).
- 캐시는 release 의 `cache` 잡만 저장하고 PR 은 복원만 한다.
- `clock-ahead`(매월·수동)는 러너 시계를 60일 앞당겨 전체 시험·e2e 를 돈다(#492). 필수 검사·배포와 무관하다. 벽시계 한도는 여기서만 `TEST_TIMEOUT_SCALE` 로 늘린다(#494).
- 새 환경 변수는 `.env.example` 에 이름만 더한다(`config/tests/test_deploy.py` 가 대조한다).

## 규칙

- 공개 저장소다. 실제 도메인·호스트·IP·비밀값·내부 역할 이름·내부 폴더 경로를 넣지 않는다. 예시는 `example.com`·`example.test`. PR 검사 plan 잡의 `scripts/ci/check_public.sh` 가 막는다.
- 키트에 있는 것을 앱에서 다시 짜지 않는다. 버그·빈 곳은 sandcorp-kit 저장소에 이슈를 낸다.
- 화면에 자기 설명 문구를 넣지 않는다. 제목·라벨·값, 빈 상태·오류만.

## git

- 이슈·명세·브랜치·커밋·PR 규칙은 project-bootstrap references/6-git-conventions.md 를 따른다.
- 리뷰 순환은 `staging` 갈래를 쓴다. `staging` 으로 가는 PR 에는 PR 검사가 돌지 않는다. PR 은 `main` 에 병합하고, Actions `release` 가 `production` 브랜치를 fast-forward 한다.
