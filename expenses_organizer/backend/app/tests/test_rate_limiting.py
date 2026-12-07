"""Rate limiting: per-IP limit on every request, per-user limits on the expensive
endpoints, and the daily Claude extraction quota per company. Uses tiny limits via
monkeypatch so no test needs hundreds of requests; ids that don't exist are used so
no Claude call or data change ever happens."""
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.api.deps import get_auth_context
from app.core.config import settings
from app.db.seed import seed_test_company_and_user
from app.db.session import SessionLocal
from app.services.auth_service import AuthContext
from app.services.rate_limit_service import RateLimiter, limiter
from main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_limiter():
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def seed_auth():
    with SessionLocal() as db:
        company, user = seed_test_company_and_user(db)
        return AuthContext(user_id=user.id, company_id=company.id, email=user.email)


@pytest.fixture
def as_user(seed_auth):
    current = {"auth": seed_auth}
    app.dependency_overrides[get_auth_context] = lambda: current["auth"]
    yield current
    app.dependency_overrides.pop(get_auth_context, None)


# --- The limiter itself ----------------------------------------------------------------


def test_limiter_allows_up_to_the_limit_then_blocks():
    rl = RateLimiter()
    assert [rl.hit("k", 3, 60) for _ in range(3)] == [None, None, None]
    retry_after = rl.hit("k", 3, 60)
    assert retry_after is not None and 0 < retry_after <= 60
    assert rl.hit("other-key", 3, 60) is None  # keys are independent


def test_limiter_window_slides():
    rl = RateLimiter()
    assert rl.hit("k", 1, 0.3) is None
    assert rl.hit("k", 1, 0.3) is not None
    time.sleep(0.35)
    assert rl.hit("k", 1, 0.3) is None


def test_rejected_requests_do_not_extend_the_block():
    rl = RateLimiter()
    rl.hit("k", 1, 0.3)
    for _ in range(20):
        rl.hit("k", 1, 0.3)  # hammering while blocked
    time.sleep(0.35)
    assert rl.hit("k", 1, 0.3) is None


# --- Per-user limits on expensive endpoints --------------------------------------------


def test_ai_extract_is_limited_per_user(monkeypatch, as_user):
    monkeypatch.setattr(settings, "rate_limit_ai_extract_per_minute", 2)
    missing = uuid4()
    codes = [client.post(f"/documents/{missing}/ai-extract").status_code for _ in range(2)]
    assert codes == [404, 404]  # allowed through (the document just doesn't exist)

    blocked = client.post(f"/documents/{missing}/ai-extract")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1
    # OCR shares the same budget, since it also calls Claude.
    assert client.post(f"/documents/{missing}/ocr").status_code == 429

    # Another user has their own budget.
    as_user["auth"] = AuthContext(user_id=uuid4(), company_id=as_user["auth"].company_id, email="b@test.local")
    assert client.post(f"/documents/{missing}/ai-extract").status_code == 404


def test_upload_and_batch_limits(monkeypatch, as_user):
    monkeypatch.setattr(settings, "rate_limit_upload_per_minute", 1)
    monkeypatch.setattr(settings, "rate_limit_batch_extract_per_minute", 1)
    bad_file = {"file": ("x.pdf", b"not a pdf", "application/pdf")}
    assert client.post("/documents/upload", files=bad_file).status_code == 400  # counted, then rejected
    assert client.post("/documents/upload", files=bad_file).status_code == 429

    assert client.post("/documents/batch-extract", json={"document_ids": [str(uuid4())]}).status_code == 202
    assert client.post("/documents/batch-extract", json={"document_ids": [str(uuid4())]}).status_code == 429


def test_limits_can_be_disabled(monkeypatch, as_user):
    monkeypatch.setattr(settings, "rate_limit_ai_extract_per_minute", 1)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    missing = uuid4()
    assert {client.post(f"/documents/{missing}/ai-extract").status_code for _ in range(3)} == {404}


# --- Daily Claude quota per company ----------------------------------------------------


def test_daily_ai_quota_blocks_extractions(monkeypatch, as_user):
    monkeypatch.setattr(settings, "daily_ai_extractions_per_company", 5)
    monkeypatch.setattr(deps, "ai_extractions_last_24h", lambda db, company_id: 5)

    response = client.post(f"/documents/{uuid4()}/ai-extract")
    assert response.status_code == 429
    assert "límite diario de 5" in response.json()["detail"]

    # A batch is checked against the number of documents it would extract.
    monkeypatch.setattr(deps, "ai_extractions_last_24h", lambda db, company_id: 3)
    too_many = client.post("/documents/batch-extract", json={"document_ids": [str(uuid4()) for _ in range(3)]})
    assert too_many.status_code == 429
    fits = client.post("/documents/batch-extract", json={"document_ids": [str(uuid4()) for _ in range(2)]})
    assert fits.status_code == 202


def test_quota_counts_real_extractions(seed_auth):
    """The counter query runs against the real database without errors."""
    with SessionLocal() as db:
        assert deps.ai_extractions_last_24h(db, seed_auth.company_id) >= 0


# --- Per-IP limit on every request -----------------------------------------------------


def test_ip_limit_applies_before_auth(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_ip_per_minute", 3)
    ip = {"CF-Connecting-IP": "203.0.113.7"}
    assert [client.get("/vendors", headers=ip).status_code for _ in range(3)] == [401, 401, 401]
    blocked = client.get("/vendors", headers=ip)
    assert blocked.status_code == 429
    assert "retry-after" in blocked.headers

    # Health checks (Render, uptime pings) are never limited.
    assert client.get("/health", headers=ip).status_code == 200
    # A different client IP is unaffected.
    assert client.get("/vendors", headers={"CF-Connecting-IP": "203.0.113.8"}).status_code == 401


def test_ip_limit_cannot_be_dodged_with_x_forwarded_for(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_ip_per_minute", 2)
    codes = [
        client.get("/vendors", headers={"X-Forwarded-For": f"10.0.0.{n}"}).status_code for n in range(4)
    ]
    assert codes[-1] == 429


def test_rate_limited_response_keeps_cors_headers(monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_ip_per_minute", 1)
    origin = settings.cors_allow_origins_list[0]
    headers = {"Origin": origin, "CF-Connecting-IP": "203.0.113.9"}
    client.get("/vendors", headers=headers)
    blocked = client.get("/vendors", headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers.get("access-control-allow-origin") == origin
    assert "retry-after" in blocked.headers.get("access-control-expose-headers", "").lower()
