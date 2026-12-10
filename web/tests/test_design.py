"""디자인 시스템: 받은 판이 MANIFEST 해시와 같고, 앱 템플릿·CSS 에 원시 색이 없고,
정적 파일이 캐시 규칙대로 나간다."""

import hashlib
import json
import re
from pathlib import Path

from django.test import Client

from web.templatetags.ax import DESIGN_VERSION

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / "web" / "static" / "design" / DESIGN_VERSION
RAW_COLOR = re.compile(
    r"(?<![\w&/-])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])|\b(?:rgba?|hsla?)\("
)


def test_design_files_match_manifest() -> None:
    manifest = json.loads((DESIGN / "MANIFEST.json").read_text())
    assert manifest["tag"] == DESIGN_VERSION
    on_disk = {
        p.relative_to(DESIGN).as_posix()
        for p in DESIGN.rglob("*")
        if p.is_file() and p.name != "MANIFEST.json"
    }
    assert on_disk == set(manifest["files"])
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((DESIGN / name).read_bytes()).hexdigest() == digest, name


def _ours() -> list[Path]:
    templates = [p for p in ROOT.glob("*/templates/**/*.html")]
    static = [p for p in (ROOT / "web" / "static").rglob("*") if p.suffix in {".css", ".js"}]
    return templates + [p for p in static if DESIGN not in p.parents and "design" not in p.parts]


def test_no_raw_colors_outside_the_design_system() -> None:
    files = _ours()
    assert any(p.name == "ax.css" for p in files)
    found = [
        f"{p.relative_to(ROOT)}:{n}: {m.group(0)}"
        for p in files
        for n, line in enumerate(p.read_text().splitlines(), 1)
        for m in RAW_COLOR.finditer(line)
    ]
    assert found == []


def test_raw_color_check_catches_hex_and_rgb() -> None:
    assert RAW_COLOR.search("color: #fff;") and RAW_COLOR.search("background: rgb(0 0 0)")
    assert not RAW_COLOR.search('href="#main"') and not RAW_COLOR.search("&#123;")


def test_static_files_are_served_with_cache_rules(client: Client, db: None) -> None:
    design = client.get(f"/assets/design/{DESIGN_VERSION}/sandcorp.css")
    assert design.status_code == 200
    assert "immutable" in design["Cache-Control"]
    design.close()  # FileResponse 는 파일을 열어 둔다
    ours = client.get("/assets/ax/ax.css")
    assert ours.status_code == 200 and ours["Cache-Control"] == "no-cache"
    ours.close()
    assert client.get("/assets/../config/settings.py").status_code in {400, 404}  # 폴더 밖은 막는다
