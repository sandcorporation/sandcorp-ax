#!/usr/bin/env bash
# 이미지에 들어가는 입력의 해시 태그를 찍는다. 같은 내용은 다시 굽지 않는다(release.yml).
# 목록은 .dockerignore 허용 목록(`!` 줄)에서 읽는다(시험 폴더는 이미지에 없다).
#   bash scripts/ci/image_inputs.sh   →  in-<16진수 32자>
set -euo pipefail
mapfile -t allowed < <(sed -n 's/^!//p' .dockerignore)
files="$(git ls-tree -r HEAD -- Dockerfile .dockerignore "${allowed[@]}" | grep -v "/tests/")"
[ -n "$files" ] || { echo "이미지 입력이 없다" >&2; exit 1; }
printf 'in-%s\n' "$(sha256sum <<<"$files" | cut -c1-32)"
