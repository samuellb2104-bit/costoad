"""Team management: inviting users by email, listing a company's members with their
invitation status, resending invitations and removing members.

Passwords never pass through this backend: Supabase Auth emails an invitation link,
the invitee opens it and sets their own password in the frontend. Here we only
create the matching local user + company membership (same UUID as in Supabase), so
the invitee can use the app as soon as they've set the password."""
from __future__ import annotations

import json
import re
import uuid
from urllib import error, parse, request

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.company import Company
from app.models.company_member import CompanyMember
from app.models.user import User
from app.schemas.team import MeRead, TeamMemberRead
from app.services.auth_service import AuthContext

MANAGED_BY_SUPABASE = "managed-by-supabase-auth"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SupabaseAdminError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _admin_request(method: str, path: str, body: dict | None = None, query: dict | None = None) -> dict | None:
    """Calls the Supabase Auth admin API with the service-role key (server side only)."""
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise SupabaseAdminError(500, "Supabase is not configured.")
    url = f"{settings.supabase_url.rstrip('/')}/auth/v1/{path}"
    if query:
        url = f"{url}?{parse.urlencode(query)}"
    headers = {
        "Authorization": f"Bearer {settings.supabase_service_role_key}",
        "apikey": settings.supabase_service_role_key,
        "Content-Type": "application/json",
    }
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = request.Request(url, data=data, headers=headers, method=method)
    try:
        with request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("msg") or parsed.get("message") or parsed.get("error_description") or detail
        except ValueError:
            pass
        raise SupabaseAdminError(exc.code, detail) from exc
    except error.URLError as exc:
        raise SupabaseAdminError(502, f"Could not reach Supabase Auth: {exc.reason}") from exc


def send_supabase_invite(email: str, full_name: str) -> dict:
    """Creates the user in Supabase Auth (if needed) and emails them the invitation
    link. Re-inviting someone who hasn't accepted yet just sends a fresh email."""
    return _admin_request(
        "POST",
        "invite",
        body={"email": email, "data": {"full_name": full_name}},
        query={"redirect_to": settings.frontend_url},
    )


def get_supabase_user(user_id: uuid.UUID) -> dict | None:
    try:
        return _admin_request("GET", f"admin/users/{user_id}")
    except SupabaseAdminError as exc:
        if exc.status_code == 404:
            return None
        raise


def delete_supabase_user(user_id: uuid.UUID) -> None:
    try:
        _admin_request("DELETE", f"admin/users/{user_id}")
    except SupabaseAdminError as exc:
        if exc.status_code != 404:  # already gone is fine
            raise


def normalize_email(email: str) -> str:
    normalized = email.strip().lower()
    if not _EMAIL_RE.match(normalized):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El correo no es válido.")
    return normalized


def _bad_gateway(exc: SupabaseAdminError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=f"No se pudo enviar la invitación con Supabase ({exc.status_code}): {exc}",
    )


def _member_status(supabase_user: dict | None) -> str:
    if supabase_user is None:
        return "unknown"
    return "active" if supabase_user.get("email_confirmed_at") else "pending"


def _to_member_read(user: User, membership: CompanyMember, supabase_user: dict | None, current_user_id) -> TeamMemberRead:
    return TeamMemberRead(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        member_role=membership.member_role,
        status=_member_status(supabase_user),
        invited_at=(supabase_user or {}).get("invited_at"),
        last_sign_in_at=(supabase_user or {}).get("last_sign_in_at"),
        is_current_user=user.id == current_user_id,
    )


def get_me(db: Session, auth: AuthContext) -> MeRead:
    user = db.get(User, auth.user_id)
    company = db.get(Company, auth.company_id)
    return MeRead(
        user_id=auth.user_id,
        email=auth.email,
        full_name=user.full_name if user else auth.email,
        member_role=auth.member_role,
        company_name=company.name if company else "",
        can_manage_team=auth.can_manage_team,
    )


def _membership(db: Session, company_id: uuid.UUID, user_id: uuid.UUID) -> tuple[User, CompanyMember]:
    membership = (
        db.query(CompanyMember)
        .filter(CompanyMember.company_id == company_id, CompanyMember.user_id == user_id)
        .first()
    )
    user = db.get(User, user_id) if membership else None
    if membership is None or user is None:
        # Same answer for "doesn't exist" and "belongs to another company" (anti-IDOR).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Usuario no encontrado.")
    return user, membership


def list_members(db: Session, company_id: uuid.UUID, current_user_id: uuid.UUID | None = None) -> list[TeamMemberRead]:
    rows = (
        db.query(User, CompanyMember)
        .join(CompanyMember, CompanyMember.user_id == User.id)
        .filter(CompanyMember.company_id == company_id)
        .order_by(User.full_name)
        .all()
    )
    members = []
    for user, membership in rows:
        try:
            supabase_user = get_supabase_user(user.id)
        except SupabaseAdminError:
            supabase_user = None
        members.append(_to_member_read(user, membership, supabase_user, current_user_id))
    return members


def invite_member(
    db: Session,
    company_id: uuid.UUID,
    email: str,
    full_name: str,
    member_role: str = "member",
    current_user_id: uuid.UUID | None = None,
) -> TeamMemberRead:
    email = normalize_email(email)
    full_name = full_name.strip()
    if not full_name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="El nombre es obligatorio.")

    existing = db.query(User).filter(User.email == email).first()
    if existing is not None:
        membership = (
            db.query(CompanyMember)
            .filter(CompanyMember.company_id == company_id, CompanyMember.user_id == existing.id)
            .first()
        )
        if membership is not None:
            return resend_invitation(db, company_id, existing.id, current_user_id)
        # Belongs to another company: don't reveal which one.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ese correo ya tiene una cuenta en CostOad.")

    try:
        supabase_user = send_supabase_invite(email, full_name)
    except SupabaseAdminError as exc:
        if exc.status_code == 422:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Ese correo ya tiene una cuenta en CostOad."
            ) from exc
        raise _bad_gateway(exc) from exc

    user_id = uuid.UUID(supabase_user["id"])
    try:
        user = User(id=user_id, full_name=full_name, email=email, password_hash=MANAGED_BY_SUPABASE, role="user")
        db.add(user)
        db.flush()
        membership = CompanyMember(company_id=company_id, user_id=user_id, member_role=member_role)
        db.add(membership)
        db.commit()
    except Exception:
        # Keep both sides consistent: without a local account the invitee couldn't use
        # the app anyway, and leaving the Supabase user would block re-inviting them.
        db.rollback()
        delete_supabase_user(user_id)
        raise
    return _to_member_read(user, membership, supabase_user, current_user_id)


def resend_invitation(
    db: Session, company_id: uuid.UUID, user_id: uuid.UUID, current_user_id: uuid.UUID | None = None
) -> TeamMemberRead:
    user, membership = _membership(db, company_id, user_id)
    try:
        supabase_user = get_supabase_user(user.id)
    except SupabaseAdminError as exc:
        raise _bad_gateway(exc) from exc
    if supabase_user is not None and supabase_user.get("email_confirmed_at"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Este usuario ya aceptó la invitación. Si olvidó la contraseña, puede recuperarla desde el login.",
        )
    try:
        supabase_user = send_supabase_invite(user.email, user.full_name)
    except SupabaseAdminError as exc:
        raise _bad_gateway(exc) from exc
    return _to_member_read(user, membership, supabase_user, current_user_id)


def remove_member(db: Session, company_id: uuid.UUID, acting_user_id: uuid.UUID, user_id: uuid.UUID) -> None:
    if user_id == acting_user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No puedes eliminar tu propio usuario.")
    user, _ = _membership(db, company_id, user_id)
    # Supabase first: if that fails nothing has changed and the user still can't log
    # in to a half-deleted account. Their documents stay with the company
    # (uploaded_by and other references are SET NULL).
    try:
        delete_supabase_user(user.id)
    except SupabaseAdminError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=f"No se pudo eliminar el usuario en Supabase: {exc}"
        ) from exc
    db.delete(user)
    db.commit()
