import pytest

from app.services.rate_limit_service import limiter


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Every TestClient request comes from the same fake IP, so without a reset the
    per-IP/per-user counters would carry over between tests and cause random 429s."""
    limiter.reset()
    yield
