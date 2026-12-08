from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_auth_context, rate_limit
from app.db.session import get_db
from app.schemas.team import InvitationCreate, MeRead, TeamMemberRead
from app.services.auth_service import AuthContext
from app.services.team_service import get_me, invite_member, list_members, remove_member, resend_invitation

router = APIRouter(prefix="/team", tags=["team"])


def require_team_manager(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if not auth.can_manage_team:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Solo el administrador de la empresa puede gestionar usuarios.",
        )
    return auth


def require_team_manager_rate_limited(
    auth: AuthContext = Depends(rate_limit("invite", "rate_limit_invite_per_minute")),
) -> AuthContext:
    # Invitations send real emails, so they get their own (low) per-user limit.
    return require_team_manager(auth)


@router.get("/me", response_model=MeRead)
def read_me(db: Session = Depends(get_db), auth: AuthContext = Depends(get_auth_context)):
    """Who is logged in, their company and whether they can manage its users."""
    return get_me(db, auth)


@router.get("/members", response_model=list[TeamMemberRead])
def read_members(db: Session = Depends(get_db), auth: AuthContext = Depends(require_team_manager)):
    return list_members(db, auth.company_id, current_user_id=auth.user_id)


@router.post("/invitations", response_model=TeamMemberRead, status_code=status.HTTP_201_CREATED)
def create_invitation(
    payload: InvitationCreate,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_team_manager_rate_limited),
):
    """Emails an invitation to join the caller's company; the invitee sets their own
    password from the link. Inviting someone still pending just resends the email."""
    return invite_member(
        db,
        auth.company_id,
        email=payload.email,
        full_name=payload.full_name,
        member_role=payload.member_role,
        current_user_id=auth.user_id,
    )


@router.post("/members/{user_id}/resend-invitation", response_model=TeamMemberRead)
def resend(
    user_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_team_manager_rate_limited),
):
    return resend_invitation(db, auth.company_id, user_id, current_user_id=auth.user_id)


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_member(
    user_id: UUID,
    db: Session = Depends(get_db),
    auth: AuthContext = Depends(require_team_manager),
):
    """Removes the user's access (their login and membership). The documents they
    uploaded stay with the company."""
    remove_member(db, auth.company_id, auth.user_id, user_id)
