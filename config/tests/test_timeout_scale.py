import pytest

import conftest


def _limit(item: pytest.Item) -> tuple[object, object]:
    """pytest-timeout 이 읽는 가장 가까운 표시."""
    marker = item.get_closest_marker("timeout")
    assert marker
    return marker.args[0], marker.kwargs.get("func_only")


@pytest.mark.timeout(3, func_only=True)
def test_timeout_scale_lengthens_the_marker(request: pytest.FixtureRequest) -> None:
    scale = conftest.TIMEOUT_SCALE  # PR 검사는 1 — 3초 그대로
    assert _limit(request.node) == (3 * scale, True)
    assert 2_500 * scale == conftest.PAGE_WAIT_MS

    conftest.scale_timeouts([request.node], 4)

    assert _limit(request.node) == (3 * scale * 4, True)
