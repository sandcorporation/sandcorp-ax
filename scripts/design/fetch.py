"""디자인 시스템(sandcorp-design) 태그 판과 그 글꼴을 `web/static/design/<태그>/` 에 받는다.

받은 파일은 저장소에 커밋한다(이미지·시험이 바깥 네트워크 없이 돈다). 판을 올릴 때만 다시 돌린다:

    python3 -I scripts/design/fetch.py v0.8.0

- `sandcorp.css` — 태그의 `dist/sandcorp.css`(태그가 가리키는 커밋을 함께 적는다)
- `fonts/` — 태그의 `src/fonts.css` 가 부르는 npm 판
  (pretendard·@fontsource-variable/jetbrains-mono)을 레지스트리 tarball 로 받아
  integrity(sha512)를 맞춰 본 뒤 CSS·woff2 만 꺼낸다
- `fonts.css` — 위 두 CSS 를 부르는 한 장(`src/fonts.css` 와 같은 일)
- `MANIFEST.json` — 태그·커밋·npm 판과 파일마다 sha256. `web/tests/test_design.py` 가 대조한다
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO = "sandcorporation/sandcorp-design"
ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "web" / "static" / "design"
FONT_PACKAGES = {
    # 패키지: (판, tarball 안 CSS, 꺼낼 파일 접두사)
    "pretendard": (
        "1.3.9",
        "package/dist/web/variable/pretendardvariable-dynamic-subset.css",
        "package/dist/web/variable/woff2-dynamic-subset/",
    ),
    "@fontsource-variable/jetbrains-mono": ("5.3.0", "package/wght.css", "package/files/"),
}


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:
        data: bytes = r.read()
    return data


def get_json(url: str) -> dict:  # type: ignore[type-arg]
    return json.loads(get(url))


def tag_commit(tag: str) -> str:
    ref = get_json(f"https://api.github.com/repos/{REPO}/git/refs/tags/{tag}")["object"]
    if ref["type"] == "tag":  # 주석 달린 태그
        ref = get_json(ref["url"])["object"]
    return str(ref["sha"])


def npm(name: str, version: str) -> tarfile.TarFile:
    meta = get_json(f"https://registry.npmjs.org/{name}/{version}")["dist"]
    body = get(meta["tarball"])
    algo, want = meta["integrity"].split("-", 1)
    got = base64.b64encode(hashlib.new(algo, body).digest()).decode()
    if got != want:
        sys.exit(f"{name}@{version}: integrity 가 맞지 않는다")
    return tarfile.open(fileobj=io.BytesIO(body), mode="r:gz")


def main(tag: str) -> None:
    out = STATIC / tag
    if out.exists():
        shutil.rmtree(out)
    (out / "fonts").mkdir(parents=True)
    commit = tag_commit(tag)
    raw = f"https://raw.githubusercontent.com/{REPO}/{commit}"
    (out / "sandcorp.css").write_bytes(get(f"{raw}/dist/sandcorp.css"))
    upstream_fonts = get(f"{raw}/src/fonts.css").decode()

    imports = []
    packages = {}
    for name, (version, css, prefix) in FONT_PACKAGES.items():
        if name not in upstream_fonts.replace("pretendard/", "pretendard"):
            sys.exit(f"{tag} 의 src/fonts.css 가 {name} 을 부르지 않는다 — 목록을 고친다")
        folder = name.rsplit("/", 1)[-1]
        with npm(name, version) as tar:
            for member in tar.getmembers():
                keep = (
                    member.name == css
                    or member.name.startswith("package/LICENSE")
                    or (member.name.startswith(prefix) and member.name.endswith(".woff2"))
                )
                if not member.isfile() or not keep:
                    continue
                rel = member.name.removeprefix("package/")
                dest = out / "fonts" / folder / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None
                dest.write_bytes(source.read())
        imports.append(f'@import "fonts/{folder}/{css.removeprefix("package/")}";')
        packages[name] = version
    (out / "fonts.css").write_text(
        f"/* sandcorp-design {tag} src/fonts.css 와 같은 일: 글꼴 자체 호스팅. */\n"
        + "\n".join(imports)
        + "\n"
    )

    files = {
        p.relative_to(out).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(out.rglob("*"))
        if p.is_file()
    }
    manifest = {"repo": REPO, "tag": tag, "commit": commit, "fonts": packages, "files": files}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    print(f"{tag} ({commit[:12]}) · 파일 {len(files)}개 → {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "v0.8.0")
