#!/usr/bin/env bash
# CI 의 시험 DB(pr-check.yml·release.yml). 로컬은 `make db`.
#   bash scripts/ci/db.sh start            백그라운드로 띄운다(설치와 겹친다)
#   bash scripts/ci/db.sh wait             준비를 기다리고 설정을 찍는다
#   bash scripts/ci/db.sh restore <덤프>   덤프를 템플릿 DB 로 되살린다
#   bash scripts/ci/db.sh dump <덤프>      마이그레이션을 적용한 DB 를 덤프로 남긴다
# 서비스 컨테이너는 서버 설정(-c)을 못 받는다. 시험 DB 는 디스크에 쓰지 않는다(18 이미지의 자료
# 폴더는 /var/lib/postgresql 아래). 이미지는 Docker Hub 미러에서 digest 로 받는다.
set -euo pipefail
image=mirror.gcr.io/library/postgres:18-alpine@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71
name=ci-db
log="${RUNNER_TEMP:-/tmp}/ci-db.log"
sql() { docker exec -i "$name" psql -q -v ON_ERROR_STOP=1 -U ax "$@"; }

case "${1:-}" in
  start)
    (docker run -d --name "$name" --tmpfs /var/lib/postgresql -p 45432:5432 \
      -e POSTGRES_USER=ax -e POSTGRES_PASSWORD=local-only -e POSTGRES_DB=ax \
      "$image" -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c jit=off \
      >"$log" 2>&1 &)
    ;;
  wait)
    # 초기화 중의 임시 서버는 TCP 를 열지 않는다 — TCP 가 열리면 본 서버다.
    ready() { docker exec "$name" pg_isready -q -h 127.0.0.1 -U ax -d ax 2>/dev/null; }
    timeout 60 bash -c "name=$name; $(declare -f ready); until ready; do sleep 0.2; done" ||
      { cat "$log"; docker logs --tail 20 "$name"; exit 1; }
    sql -d ax -At -c "select name || '=' || setting from pg_settings where name in
      ('data_directory', 'fsync', 'synchronous_commit', 'full_page_writes', 'jit') order by name"
    docker exec "$name" sh -c 'df -PT "$PGDATA"'
    ;;
  restore)
    sql -d ax -c 'create database ax_template'
    sql -d ax_template -o /dev/null <"$2"
    ;;
  dump)
    mkdir -p "$(dirname "$2")"
    docker exec "$name" pg_dump -U ax --no-owner ax >"$2"
    ;;
  *) echo "쓰는 법: db.sh start|wait|restore <덤프>|dump <덤프>" >&2; exit 2 ;;
esac
