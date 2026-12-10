#!/usr/bin/env bash
# 고정한 판의 actionlint 로 워크플로를 검사한다(linux amd64).
set -euo pipefail
version=1.7.12
sum=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
dir="$(mktemp -d)"
trap 'rm -rf "$dir"' EXIT
curl -fsSL --max-time 60 -o "$dir/actionlint.tar.gz" \
  "https://github.com/rhysd/actionlint/releases/download/v$version/actionlint_${version}_linux_amd64.tar.gz"
echo "$sum  $dir/actionlint.tar.gz" | sha256sum -c --quiet
tar -xzf "$dir/actionlint.tar.gz" -C "$dir" actionlint
"$dir/actionlint" -color
