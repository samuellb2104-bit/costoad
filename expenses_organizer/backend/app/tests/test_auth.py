"""Tests for the login/auth path: `get_auth_context` (Authorization header -> 401s)
and `resolve_auth_context` (Supabase user -> local user -> company membership).

Supabase Auth is called for real for the "bad token" case; for the rest the Supabase
call is replaced so the test controls which user id Supabase "returns", while the
local users/memberships are real rows in the Supabase Postgres (cleaned up after)."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.seed import seed_test_company_and_user
from app.db.session import SessionLocal
from app.models.company_member import CompanyMember
from app.models.user import User
from app.services import auth_service
from app.services.auth_service import AuthError, resolve_auth_context
from main import app

client = TestClient(app)

PROTECTED_ENDPOINTS = [
    ("get", "/documents"),
    ("get", "/documents/export"),
    ("get", "/vendors"),
    ("get", "/expense-categories"),
    ("get", "/reports/expense-summary"),
    ("get", "/reports/probable-duplicates"),
]


def _fake_supabase(monkeypatch, payload):
    monkeypatch.setattr(auth_service, "_fetch_supabase_user", lambda _token: payload)


@pytest.fixture
def temp_user():
    """A local user with no company membership; tests can deactivate it or add one."""
    with SessionLocal() as db:
        user = User(
            full_name="Auth Test User",
            email=f"auth-test-{uuid4().hex[:10]}@expenses-organizer.local",
            password_hash="not-a-real-hash",
        )
        db.add(user)
        db.commit()
        user_id = user.id
    yield user_id
    with SessionLocal() as db:
        db.query(CompanyMember).filter(CompanyMember.user_id == user_id).delete()
        db.query(User).filter(User.id == user_id).delete()
        db.commit()


# --- Authorization header handling (get_auth_context) ---------------------------------


@pytest.mark.parametrize("method,path", PROTECTED_ENDPOINTS)
def test_protected_endpoints_reject_missing_header(method, path):
    response = getattr(client, method)(path)
    assert response.status_code == 401
    assert response.json()["detail"] == "Missing or invalid Authorization header."


@pytest.mark.parametrize("header", ["Basic dXNlcjpwYXNz", "Token abc", "abc"])
def test_rejects_non_bearer_authorization(header):
    response = client.get("/documents", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["detail"] == "Missing or invalid Authorization header."


def test_real_supabase_rejects_forged_token():
    """A made-up token must be rejected by the real Supabase Auth, not just locally."""
    response = client.get("/documents", headers={"Authorization": "Bearer not-a-real-supabase-token"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid or expired session."


def test_health_endpoints_stay_public():
    assert client.get("/health").status_code == 200


# --- Resolving the Supabase user to a local account (resolve_auth_context) -------------


def test_valid_login_resolves_user_and_company(monkeypatch):
    with SessionLocal() as db:
        company, user = seed_test_company_and_user(db)
        company_id, user_id, email = company.id, user.id, user.email
    _fake_supabase(monkeypatch, {"id": str(user_id), "email": email})

    with SessionLocal() as db:
        auth = resolve_auth_context(db, "token")
    assert auth.user_id == user_id
    assert auth.company_id == company_id
    assert auth.email == email

    # And end to end through a real protected endpoint.
    response = client.get("/vendors", headers={"Authorization": "Bearer token"})
    assert response.status_code == 200


def test_company_comes_from_membership_not_from_the_client(monkeypatch):
    """Nothing the client sends can choose the company: it is always the membership's."""
    with SessionLocal() as db:
        company, user = seed_test_company_and_user(db)
        company_id, user_id = company.id, user.id
    _fake_supabase(monkeypatch, {"id": str(user_id), "email": "x@y.z", "company_id": str(uuid4())})
    with SessionLocal() as db:
        assert resolve_auth_context(db, "token").company_id == company_id


def test_supabase_user_without_local_account_is_rejected(monkeypatch):
    _fake_supabase(monkeypatch, {"id": str(uuid4()), "email": "ghost@example.com"})
    with SessionLocal() as db, pytest.raises(AuthError, match="No local account"):
        resolve_auth_context(db, "token")

    response = client.get("/documents", headers={"Authorization": "Bearer token"})
    assert response.status_code == 401


def test_inactive_user_is_rejected(monkeypatch, temp_user):
    with SessionLocal() as db:
        company, _ = seed_test_company_and_user(db)
        db.add(CompanyMember(company_id=company.id, user_id=temp_user, member_role="member"))
        db.get(User, temp_user).is_active = False
        db.commit()
    _fake_supabase(monkeypatch, {"id": str(temp_user), "email": "x@y.z"})
    with SessionLocal() as db, pytest.raises(AuthError, match="No local account"):
        resolve_auth_context(db, "token")


def test_user_without_company_membership_is_rejected(monkeypatch, temp_user):
    _fake_supabase(monkeypatch, {"id": str(temp_user), "email": "x@y.z"})
    with SessionLocal() as db, pytest.raises(AuthError, match="not a member of any company"):
        resolve_auth_context(db, "token")

    response = client.get("/documents", headers={"Authorization": "Bearer token"})
    assert response.status_code == 401
    assert response.json()["detail"] == "This user is not a member of any company."


@pytest.mark.parametrize("payload", [{}, {"email": "x@y.z"}, {"id": "not-a-uuid"}, {"id": ""}])
def test_malformed_supabase_payload_is_rejected(monkeypatch, payload):
    _fake_supabase(monkeypatch, payload)
    with SessionLocal() as db, pytest.raises(AuthError, match="Invalid session payload"):
        resolve_auth_context(db, "token")


def test_missing_supabase_config_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "")
    with pytest.raises(AuthError, match="not configured"):
        auth_service._fetch_supabase_user("token")
    response = client.get("/documents", headers={"Authorization": "Bearer token"})
    assert response.status_code == 401
