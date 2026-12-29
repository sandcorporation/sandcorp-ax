export TEST_CPU_LIMIT ?= 1.0
export DEV_DB_PORT ?= 45432
export DB_HOST ?= 127.0.0.1
export DB_PORT ?= $(DEV_DB_PORT)
export DB_NAME ?= ax
export DB_USER ?= ax
export DB_PASSWORD ?= local-only
UV ?= uv run --locked

.PHONY: check lint ci-lint typecheck test db down run worker migrate

check: lint ci-lint typecheck test

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .

# CI 규칙: 잡 한도 · 시험 쪼개기 금지 · 마이그레이션 누락·충돌(DB 없이 돈다).
ci-lint:
	python3 scripts/ci/check_timeouts.py
	python3 scripts/ci/split-lint.py .
	python3 scripts/ci/check_waits.py
	python3 scripts/ci/check_direction.py
	$(UV) python manage.py makemigrations --check --dry-run --settings=config.settings_test

typecheck:
	$(UV) mypy

# CI 는 서비스 컨테이너의 DB 를 쓴다.
db:
	@if [ -z "$$CI" ]; then docker compose up -d --wait db && $(UV) python -m config.test_db_template; fi

test: db
	$(UV) pytest -q $(PYTEST_ARGS)

down:
	docker compose down -v

# 로컬 실행: `.env` 값을 셸에 올린 뒤 부른다.
migrate: db
	$(UV) python manage.py migrate

run: db
	$(UV) python manage.py runserver 127.0.0.1:8000

worker:
	$(UV) python manage.py kit_worker
