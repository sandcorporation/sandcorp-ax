# sandcorp-ax

AX 서비스 — 업무 AI 전환, 멀티테넌트. 명세: #1

| | |
|---|---|
| 스택 | Django 6 · PostgreSQL · sandcorp-kit · uv |
| 개발 | `make db` → `make check` |
| 배포 | `main` → Actions `release` → `production` → Jenkins |
| 환경 변수 | `.env.example` |
| 공개 저장소 검사 | `bash scripts/ci/check_public.sh` |
