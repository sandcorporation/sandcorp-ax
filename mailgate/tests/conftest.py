from collections.abc import Iterator

import pytest
from django.test import override_settings

from mailgate.tests import hooks


@pytest.fixture(autouse=True)
def _hooks() -> Iterator[None]:
    hooks.CALLS.clear()
    with override_settings(AX_MAIL_HOOKS=hooks.HOOKS):
        yield
