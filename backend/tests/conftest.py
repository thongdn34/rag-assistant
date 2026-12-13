import os

import pytest

from app.core.ratelimit import limiter
from app.core.settings import get_settings

# Tests use placeholder and test-only JWT secrets.
os.environ.setdefault("APP_ENV", "dev")


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> None:
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    limiter.reset()
