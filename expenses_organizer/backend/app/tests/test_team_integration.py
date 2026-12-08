"""Team management (invitations, members, removal) against the real Supabase Postgres.
The Supabase Auth admin API is replaced by an in-memory fake so tests never send real
invitation emails; everything on our side (users, memberships, permissions, tenant
isolation, consistency when something fails) runs for real."""
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_auth_context
from app.core.config import settings
from app.db.session import SessionLocal
from app.models.company import Company
from app.models.company_member import CompanyMember
from app.models.document import Document
from app.models.user import User
from app.services import auth_service, team_service
from app.services.auth_service import AuthContext
from app.services.team_service import SupabaseAdminError
from main import app

client = TestClient(app)


class FakeSupabaseAuth:
    def __init__(self):
        self.users: dict[str, dict] = {}  # id -> user
        self.invites: list[str] = []
        self.deleted: list[str] = []
        self.fail_invite_with: SupabaseAdminError | None = None
        self.fail_delete_with: SupabaseAdminError | None = None

    def invite(self, email, full_name):
        if self.fail_invite_with:
            raise self.fail_invite_with
        self.invites.append(email)
        user = next((u for u in self.users.values() if u["email"] == email), None)
        if user is None:
            user = {"id": str(uuid4()), "email": email, "invited_at": "2026-12-07T10:00:00Z", "email_confirmed_at": None}
            self.users[user["id"]] = user
        return user

    def get(self, user_id):
        return self.users.get(str(user_id))

    def delete(self, user_id):
        if self.fail_delete_with:
            raise self.fail_delete_with
        self.deleted.append(str(user_id))
        self.users.pop(str(user_id), None)

    def accept(self, user_id):
        self.users[str(user_id)]["email_confirmed_at"] = "2026-12-07T11:00:00Z"


@pytest.fixture
def fake_supabase(monkeypatch):
    fake = FakeSupabaseAuth()
    monkeypatch.setattr(team_service, "send_supabase_invite", fake.invite)
    monkeypatch.setattr(team_service, "get_supabase_user", fake.get)
    monkeypatch.setattr(team_service, "delete_supabase_user", fake.delete)
    return fake


@pytest.fixture
def tenants(fake_supabase):
    """Company A (owner + member) and company B (owner). Acting user switchable."""
    token = uuid4().hex[:8]
    ids = {}
    with SessionLocal() as db:
        for company_key, people in (("a", ("owner", "member")), ("b", ("owner",))):
            company = Company(name=f"Team {company_key} {token}", contact_email=f"{company_key}@{token}.test")
            db.add(company)
            db.flush()
            ids[f"company_{company_key}"] = company.id
            for role in people:
                user = User(full_name=f"{role} {company_key}", email=f"{role}-{company_key}-{token}@team.test",
                            password_hash="x")
                db.add(user)
                db.flush()
                db.add(CompanyMember(company_id=company.id, user_id=user.id, member_role=role))
                ids[f"{role}_{company_key}"] = user.id
                fake_supabase.users[str(user.id)] = {"id": str(user.id), "email": user.email,
                                                     "email_confirmed_at": "2026-01-01T00:00:00Z"}
        db.commit()

    acting = {"key": "owner_a"}

    def auth():
        company_key = acting["key"][-1]
        role = acting["key"].split("_")[0]
        return AuthContext(user_id=ids[acting["key"]], company_id=ids[f"company_{company_key}"],
                           email="acting@team.test", member_role=role)

    app.dependency_overrides[get_auth_context] = auth
    try:
        yield ids, acting, token
    finally:
        app.dependency_overrides.pop(get_auth_context, None)
        with SessionLocal() as db:
            company_ids = [ids["company_a"], ids["company_b"]]
            user_ids = [m.user_id for m in db.query(CompanyMember).filter(CompanyMember.company_id.in_(company_ids))]
            user_ids += [UUID(u) for u in fake_supabase.users]  # invitees, even if membership is gone
            db.query(Document).filter(Document.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(CompanyMember).filter(CompanyMember.company_id.in_(company_ids)).delete(synchronize_session=False)
            db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
            db.query(User).filter(User.email.like(f"%{token}%")).delete(synchronize_session=False)
            db.query(Company).filter(Company.id.in_(company_ids)).delete(synchronize_session=False)
            db.commit()


def test_me_reports_role_and_company(tenants):
    ids, acting, token = tenants
    me = client.get("/team/me").json()
    assert me["member_role"] == "owner" and me["can_manage_team"] is True
    assert me["company_name"] == f"Team a {token}"

    acting["key"] = "member_a"
    assert client.get("/team/me").json()["can_manage_team"] is False


def test_regular_members_cannot_manage_the_team(tenants, fake_supabase):
    ids, acting, token = tenants
    acting["key"] = "member_a"
    assert client.get("/team/members").status_code == 403
    invite = client.post("/team/invitations", json={"email": f"x-{token}@team.test", "full_name": "X"})
    assert invite.status_code == 403
    assert client.delete(f"/team/members/{ids['owner_a']}").status_code == 403
    assert client.post(f"/team/members/{ids['owner_a']}/resend-invitation").status_code == 403
    assert fake_supabase.invites == [] and fake_supabase.deleted == []


def test_owner_invites_a_user_who_then_appears_as_pending(tenants, fake_supabase):
    ids, _, token = tenants
    email = f"  Nuevo.Usuario-{token}@Team.TEST "
    response = client.post("/team/invitations", json={"email": email, "full_name": " Nuevo Usuario "})
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == email.strip().lower()
    assert body["status"] == "pending" and body["member_role"] == "member"

    # Local account uses the same id as Supabase and belongs to the inviter's company.
    with SessionLocal() as db:
        user = db.get(User, UUID(body["user_id"]))
        assert user is not None and user.full_name == "Nuevo Usuario"
        membership = db.query(CompanyMember).filter(CompanyMember.user_id == user.id).one()
        assert membership.company_id == ids["company_a"]

    members = {m["email"]: m for m in client.get("/team/members").json()}
    assert members[body["email"]]["status"] == "pending"
    assert all(m["status"] == "active" for e, m in members.items() if e != body["email"])
    current = [m for m in members.values() if m["is_current_user"]]
    assert len(current) == 1 and current[0]["user_id"] == str(ids["owner_a"])

    # Once they open the link and set a password, they're active and can log in.
    fake_supabase.accept(body["user_id"])
    assert {m["email"]: m for m in client.get("/team/members").json()}[body["email"]]["status"] == "active"


def test_invited_user_can_authenticate_into_the_right_company(tenants, fake_supabase, monkeypatch):
    ids, _, token = tenants
    body = client.post("/team/invitations", json={"email": f"login-{token}@team.test", "full_name": "L"}).json()
    monkeypatch.setattr(auth_service, "_fetch_supabase_user", lambda _t: {"id": body["user_id"], "email": body["email"]})
    with SessionLocal() as db:
        auth = auth_service.resolve_auth_context(db, "token")
    assert auth.company_id == ids["company_a"]
    assert auth.member_role == "member" and auth.can_manage_team is False


def test_inviting_a_pending_user_again_resends_the_email(tenants, fake_supabase):
    _, _, token = tenants
    payload = {"email": f"twice-{token}@team.test", "full_name": "Twice"}
    first = client.post("/team/invitations", json=payload).json()
    second = client.post("/team/invitations", json=payload)
    assert second.status_code == 201 and second.json()["user_id"] == first["user_id"]
    assert fake_supabase.invites.count(payload["email"]) == 2

    resent = client.post(f"/team/members/{first['user_id']}/resend-invitation")
    assert resent.status_code == 200
    assert fake_supabase.invites.count(payload["email"]) == 3


def test_resending_to_an_active_user_is_refused(tenants, fake_supabase):
    ids, _, _ = tenants
    response = client.post(f"/team/members/{ids['member_a']}/resend-invitation")
    assert response.status_code == 409
    assert fake_supabase.invites == []


def test_cannot_invite_someone_from_another_company(tenants, fake_supabase):
    ids, _, token = tenants
    with SessionLocal() as db:
        other_email = db.get(User, ids["owner_b"]).email
    response = client.post("/team/invitations", json={"email": other_email.upper(), "full_name": "B"})
    assert response.status_code == 409
    assert "otra" not in response.json()["detail"].lower()  # doesn't reveal the other company
    assert fake_supabase.invites == []


@pytest.mark.parametrize("email", ["no-es-correo", "a@b", "con espacio@x.com", "@x.com"])
def test_invalid_emails_are_rejected(tenants, fake_supabase, email):
    response = client.post("/team/invitations", json={"email": email, "full_name": "X"})
    assert response.status_code in (400, 422)
    assert fake_supabase.invites == []


def test_role_must_be_member_or_owner(tenants, fake_supabase):
    _, _, token = tenants
    response = client.post(
        "/team/invitations", json={"email": f"r-{token}@team.test", "full_name": "R", "member_role": "superadmin"}
    )
    assert response.status_code == 422


def test_supabase_rejecting_existing_email_is_a_conflict(tenants, fake_supabase):
    _, _, token = tenants
    fake_supabase.fail_invite_with = SupabaseAdminError(422, "A user with this email address has already been registered")
    response = client.post("/team/invitations", json={"email": f"dup-{token}@team.test", "full_name": "D"})
    assert response.status_code == 409


def test_supabase_outage_is_reported_and_creates_nothing(tenants, fake_supabase):
    _, _, token = tenants
    fake_supabase.fail_invite_with = SupabaseAdminError(500, "boom")
    email = f"down-{token}@team.test"
    response = client.post("/team/invitations", json={"email": email, "full_name": "D"})
    assert response.status_code == 502
    with SessionLocal() as db:
        assert db.query(User).filter(User.email == email).count() == 0


def test_failed_local_save_rolls_back_the_supabase_user(tenants, fake_supabase):
    """If our database rejects the new member after Supabase created the user, the
    Supabase user is deleted again so the email can be re-invited cleanly."""
    ids, _, token = tenants
    with SessionLocal() as db, pytest.raises(Exception):
        team_service.invite_member(db, ids["company_a"], f"broken-{token}@team.test", "B", member_role="x" * 80)
    assert len(fake_supabase.deleted) == 1
    assert fake_supabase.deleted[0] not in fake_supabase.users


def test_owner_removes_a_member_and_their_documents_stay(tenants, fake_supabase):
    ids, _, token = tenants
    with SessionLocal() as db:
        doc = Document(company_id=ids["company_a"], uploaded_by=ids["member_a"], original_filename="f.pdf",
                       source_format="pdf", status="uploaded", mime_type="application/pdf", storage_path="x",
                       total_amount=Decimal("1"), document_date=date(2026, 1, 1))
        db.add(doc)
        db.commit()
        doc_id = doc.id

    response = client.delete(f"/team/members/{ids['member_a']}")
    assert response.status_code == 204
    assert fake_supabase.deleted == [str(ids["member_a"])]
    with SessionLocal() as db:
        assert db.get(User, ids["member_a"]) is None
        assert db.query(CompanyMember).filter(CompanyMember.user_id == ids["member_a"]).count() == 0
        kept = db.get(Document, doc_id)
        assert kept is not None and kept.uploaded_by is None


def test_owner_cannot_remove_themselves(tenants, fake_supabase):
    ids, _, _ = tenants
    assert client.delete(f"/team/members/{ids['owner_a']}").status_code == 400
    assert fake_supabase.deleted == []


def test_team_endpoints_are_isolated_between_companies(tenants, fake_supabase):
    ids, _, _ = tenants
    emails = {m["email"] for m in client.get("/team/members").json()}
    with SessionLocal() as db:
        assert db.get(User, ids["owner_b"]).email not in emails

    assert client.delete(f"/team/members/{ids['owner_b']}").status_code == 404
    assert client.post(f"/team/members/{ids['owner_b']}/resend-invitation").status_code == 404
    assert fake_supabase.deleted == [] and fake_supabase.invites == []
    with SessionLocal() as db:
        assert db.get(User, ids["owner_b"]) is not None


def test_failed_supabase_removal_keeps_the_user(tenants, fake_supabase):
    ids, _, _ = tenants
    fake_supabase.fail_delete_with = SupabaseAdminError(500, "boom")
    assert client.delete(f"/team/members/{ids['member_a']}").status_code == 502
    with SessionLocal() as db:
        assert db.get(User, ids["member_a"]) is not None


def test_invitation_email_links_back_to_the_frontend(monkeypatch):
    calls = []
    monkeypatch.setattr(team_service, "_admin_request", lambda *a, **kw: calls.append((a, kw)) or {"id": "x"})
    monkeypatch.setattr(settings, "frontend_url", "https://app.example.test")
    team_service.send_supabase_invite("a@b.co", "A")
    (method, path), kwargs = calls[0]
    assert (method, path) == ("POST", "invite")
    assert kwargs["query"] == {"redirect_to": "https://app.example.test"}
    assert kwargs["body"]["data"] == {"full_name": "A"}
