"""앱의 주기 작업 선언."""

from sandcorp_kit.jobs import registry


def test_app_jobs_run_again_after_shutdown_cut() -> None:
    """배포의 종료 신호에 끊긴 회차는 `retries=0` 이면 다시 돌지 않고 `timeout` 이 된다."""
    jobs = [j for j in registry.all_jobs() if not j.func.__module__.startswith("sandcorp_kit.")]

    assert jobs
    assert [j.key for j in jobs if j.retries < 1] == []
