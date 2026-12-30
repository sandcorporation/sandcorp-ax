"""배포 점검: 운영 설정은 환경 변수만으로 `kit_check --deploy` 를 지나야 한다."""

import ast
import importlib
import os
import re
import runpy
import subprocess
from pathlib import Path
from typing import Any

import pytest
from django.conf import settings
from django.test import override_settings
from sandcorp_kit.core import deploy

from config import settings as production_settings

_ROOT: Path = settings.BASE_DIR
_SETTINGS = _ROOT / "config" / "settings.py"
_ENV = {
    "DJANGO_SECRET_KEY": "test-only-" + "abcdefghij" * 5,
    "DJANGO_ALLOWED_HOSTS": "ax.example.test",
    "KIT_ENCRYPTION_KEY": "test-only-key-encryption-key",
    "SECURE_HSTS_SECONDS": "3600",
    "BACKUP_STATUS_FILE": "/var/lib/example/backup.json",
    "BACKUP_DESTINATION": "s3://example-bucket/backup",
}
_CHECKED = (
    "DEBUG",
    "SECRET_KEY",
    "ALLOWED_HOSTS",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "SECURE_PROXY_SSL_HEADER",
    "SECURE_HSTS_SECONDS",
    "SANDCORP_KIT",
)


def test_production_password_hasher_is_not_the_test_one() -> None:
    """시험용 빠른 해시(MD5)가 운영 설정에 새지 않는다."""
    hashers = getattr(production_settings, "PASSWORD_HASHERS", None)
    assert hashers is None or hashers[0] == "django.contrib.auth.hashers.PBKDF2PasswordHasher"


def _findings(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> list[str]:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DJANGO_DEBUG", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    production: dict[str, Any] = runpy.run_path(str(_SETTINGS))
    values = {name: production[name] for name in _CHECKED if name in production}
    with override_settings(**values):
        return [found.name for found in deploy.findings()]


def test_production_settings_pass_kit_deploy_check(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _findings(monkeypatch, _ENV) == []
    without_backup = {k: v for k, v in _ENV.items() if not k.startswith("BACKUP_")}
    assert _findings(monkeypatch, without_backup) == ["backup"]


def _env_example() -> dict[str, str]:
    listed = (_ROOT / ".env.example").read_text()
    return dict(line.split("=", 1) for line in listed.splitlines() if re.match(r"[A-Z]", line))


def test_every_setting_and_compose_key_is_listed_in_env_example() -> None:
    read = set(re.findall(r'env\.(?:text|flag|items)\("([A-Z0-9_]+)"', _SETTINGS.read_text()))
    prod = (_ROOT / "docker-compose.prod.yml").read_text()
    compose = set(re.findall(r"(?<!\$)\$\{([A-Z0-9_]+)", prod))  # $${..} 는 컨테이너 셸 몫
    keys = _env_example()
    assert read | compose <= set(keys)
    assert set(keys.values()) == {""}  # 키 이름만 둔다


def _kit_env_names() -> set[str]:
    """키트가 설정을 거치지 않고 환경에서 바로 읽는 `KIT_*` 이름(settings.py 로는 못 잡는다)."""
    root = Path(deploy.__file__).resolve().parents[2]
    names: set[str] = set()
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text()
        if re.search(r"\benviron\b|\bgetenv\b", text):
            names |= set(re.findall(r"""["'](KIT_[A-Z0-9_]+)["']""", text))
    return names


def test_kit_env_names_are_listed_in_env_example() -> None:
    names = _kit_env_names()
    assert {"KIT_ENCRYPTION_KEYS", "KIT_BLIND_INDEX_KEY"} <= names  # 찾는 법이 살아 있다
    assert names <= set(_env_example())


def test_production_settings_refuse_fake_helper_without_review_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """운영 환경 변수에 FAKE_HELPER 만 켜지면 설정이 뜨지 않는다."""
    with pytest.raises(RuntimeError, match="FAKE_HELPER"):
        _findings(monkeypatch, {**_ENV, "FAKE_HELPER": "1"})
    assert _findings(monkeypatch, {**_ENV, "FAKE_HELPER": "1", "KIT_ALLOW_FAKE": "1"}) == []


def test_deploy_checks_after_migrate() -> None:
    text = (_ROOT / "deploy" / "deploy.sh").read_text()
    assert text.index("manage.py migrate --noinput") < text.index("manage.py kit_check --deploy")
    assert text.index("up -d --wait db") < text.index("manage.py migrate --noinput")


_RUNS = [
    ("", 0, 5),
    ("pull db web worker", 1, 1),
    ("up -d --wait db", 1, 2),
    ("migrate", 1, 3),
    ("up -d --wait web", 2, 5),
]


@pytest.mark.parametrize(("failing", "code", "calls"), _RUNS)
def test_deploy_script(tmp_path: Path, failing: str, code: int, calls: int) -> None:
    log = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "${COMPOSE_PROJECT_NAME-unset}|${COMPOSE_FILE-unset}|$*" >>"$CALLS"\n'
        'case " $* " in *" ${FAILING:-none} "*) exit 17 ;; esac\n'
    )
    docker.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CALLS": str(log),
        "FAILING": failing,
        "APP_IMAGE": "registry.example.test/app:abc",
        "AX_DEPLOY_DIR": str(tmp_path),
        "COMPOSE_PROJECT_NAME": "from-library",
        "COMPOSE_FILE": "from-library.yml",
    }
    script = _ROOT / "deploy" / "deploy.sh"
    assert subprocess.run(["bash", str(script)], env=env, check=False).returncode == code
    lines = log.read_text().splitlines()
    assert len(lines) == calls
    prefix = (
        f"unset|unset|compose -p sandcorp-ax -f {_ROOT}/docker-compose.prod.yml"
        f" --project-directory {tmp_path} "
    )
    assert all(line.startswith(prefix) for line in lines)


def test_deploy_script_stops_without_its_own_deploy_dir(tmp_path: Path) -> None:
    """전역 DEPLOY_DIR(다른 서비스 것)이 있어도 AX_DEPLOY_DIR 이 없으면 docker 를 부르지 않는다."""
    docker = tmp_path / "docker"
    docker.write_text(f"#!/bin/sh\ntouch {tmp_path}/called\n")
    docker.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "APP_IMAGE": "registry.example.test/app:abc",
        "DEPLOY_DIR": str(tmp_path),
    }
    script = _ROOT / "deploy" / "deploy.sh"
    run = subprocess.run(
        ["bash", str(script)], env=env, check=False, capture_output=True, text=True
    )
    assert (run.returncode, run.stderr.strip()) == (1, "AX_DEPLOY_DIR 없음")
    assert not (tmp_path / "called").exists()


def _healthcheck_host(monkeypatch: pytest.MonkeyPatch, allowed: str) -> str:
    """web healthcheck 의 python 줄을 돌려 보낸 Host 머리를 받는다(서버 없이)."""
    request = importlib.import_module("urllib.request")  # 컨테이너 안 줄이 쓰는 모듈을 가린다
    prod = (_ROOT / "docker-compose.prod.yml").read_text()
    found = re.search(r'test: \["CMD", "python", "-c", "(.+)"\]', prod)
    assert found
    sent: list[Any] = []
    monkeypatch.setattr(request, "urlopen", lambda req, timeout: sent.append(req))
    monkeypatch.setenv("DJANGO_ALLOWED_HOSTS", allowed)
    exec(found[1], {})
    (req,) = sent
    assert req.full_url == "http://127.0.0.1:8000/healthz"
    return str(req.get_header("Host"))


@pytest.mark.parametrize(
    ("allowed", "host"),
    [("ax.example.test,other.example.test", "ax.example.test"), (".example.test", "example.test")],
)
def test_web_healthcheck_sends_first_allowed_host(
    monkeypatch: pytest.MonkeyPatch, allowed: str, host: str
) -> None:
    assert _healthcheck_host(monkeypatch, allowed) == host


def _images(name: str, pattern: str) -> list[str]:
    return re.findall(pattern, (_ROOT / name).read_text(), flags=re.M)


def test_outside_images_are_pinned_by_digest() -> None:
    dockerfile = _images("Dockerfile", r"^(?:FROM|COPY --from=)\s*(\S*[:/]\S*)")
    compose = _images("compose.yaml", r"^\s*image:\s*(\S+)")
    ci_db = _images("scripts/ci/db.sh", r"^image=(\S+)")
    prod_db = _images("docker-compose.prod.yml", r"^\s*image:\s*([^$\s]+)$")
    assert (len(dockerfile), len(compose), len(ci_db), len(prod_db)) == (3, 1, 1, 1)
    for image in dockerfile + compose + ci_db + prod_db:
        assert re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", image), image
    assert compose == ci_db == prod_db  # 로컬·CI·운영의 DB 가 같다
    buildkit = _images(".github/workflows/release.yml", r"driver-opts: image=(\S+)")
    assert buildkit
    for image in buildkit:
        assert re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", image), image


def test_template_cache_is_saved_under_the_looked_up_key() -> None:
    """저장 때 키를 다시 계산하면 migrate 의 부산물이 섞여 PR 검사가 캐시를 못 찾는다."""
    workflow = (_ROOT / ".github/workflows/release.yml").read_text()
    pattern = r"cache/save@\S+(?: #.*)?\s+with:\s+path: \.ci-cache/pgtpl\.sql\s+key: (.+)"
    saved = re.search(pattern, workflow)
    assert saved and saved[1] == "${{ steps.pgtpl.outputs.cache-primary-key }}"


def test_template_cache_key_is_the_same_in_every_workflow() -> None:
    pattern = r"key: (pgtpl-\$\{\{ hashFiles\(.+\) \}\})"
    keys = {
        name: re.findall(pattern, (_ROOT / ".github/workflows" / name).read_text())
        for name in ("pr-check.yml", "release.yml", "clock-ahead.yml")
    }
    assert len(keys["release.yml"]) == 1
    for name in ("pr-check.yml", "clock-ahead.yml"):
        assert keys[name] and set(keys[name]) == set(keys["release.yml"]), name


def test_workflows_pin_actions_and_drop_checkout_credentials() -> None:
    for path in sorted((_ROOT / ".github" / "workflows").glob("*.yml")):
        text = path.read_text()
        used = re.findall(r"^\s*(?:- )?uses: (\S+)", text, flags=re.M)
        for ref in used:
            assert ref.startswith("./") or re.search(r"@[0-9a-f]{40}$", ref), f"{path.name}: {ref}"
        checkouts = sum(ref.startswith("actions/checkout@") for ref in used)
        assert text.count("persist-credentials: false") == checkouts, path.name


def _permissions(text: str) -> set[str]:
    """`permissions:` 아래 `<이름>: write` 들."""
    return set(re.findall(r"^\s+([a-z-]+): write$", text, flags=re.M))


def test_release_grants_what_pr_check_asks() -> None:
    """부르는 쪽(release 의 check 잡) 상한이 pr-check 잡들이 요청하는 쓰기 권한을 다 품는다."""
    workflows = _ROOT / ".github" / "workflows"
    asked = _permissions((workflows / "pr-check.yml").read_text())
    release = (workflows / "release.yml").read_text()
    check = re.search(r"^  check:\n((?:    .*\n|\n)+)", release, flags=re.M)
    assert check
    assert asked <= _permissions(check[1])


def test_pr_check_runs_only_for_main() -> None:
    """staging 으로 가는 PR 에는 PR 검사가 돌지 않는다."""
    text = (_ROOT / ".github/workflows/pr-check.yml").read_text()
    assert re.search(r"^  pull_request:\n    branches: \[main\]$", text, flags=re.M)


def test_every_local_app_is_in_the_image() -> None:
    """이미지(`COPY . ./`)는 .dockerignore 허용 목록만 담는다 — 로컬 앱이 빠지면 부팅이 죽는다."""
    allowed = {
        line[1:].strip("/")
        for line in (_ROOT / ".dockerignore").read_text().splitlines()
        if line.startswith("!")
    }
    local = {app for app in settings.INSTALLED_APPS if (_ROOT / app / "apps.py").exists()}
    assert local and local <= allowed, sorted(local - allowed)


def test_every_local_package_the_image_imports_is_in_the_image() -> None:
    """이미지에 들어간 코드(tests 제외)가 import 하는 저장소 안 최상위 패키지도 이미지에 있다.

    Django 앱이 아닌 패키지(예: 도우미 본체)는 INSTALLED_APPS 로는 보이지 않는다.
    """
    allowed = {
        line[1:].strip("/")
        for line in (_ROOT / ".dockerignore").read_text().splitlines()
        if line.startswith("!")
    }
    imported: set[str] = set()
    for folder in sorted(x for x in allowed if (_ROOT / x).is_dir()):
        for path in (_ROOT / folder).rglob("*.py"):
            if "tests" in path.relative_to(_ROOT).parts:
                continue
            for node in ast.walk(ast.parse(path.read_bytes())):
                if isinstance(node, ast.Import):
                    imported.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    imported.add(node.module.split(".")[0])
    local = {x for x in imported if (_ROOT / x / "__init__.py").exists()}
    assert "connector" in local and local <= allowed, sorted(local - allowed)
