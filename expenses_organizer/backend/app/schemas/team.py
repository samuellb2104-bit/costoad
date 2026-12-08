from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

MemberRole = Literal["member", "owner"]
MemberStatus = Literal["active", "pending", "unknown"]


class MeRead(BaseModel):
    user_id: UUID
    email: str
    full_name: str
    member_role: str
    company_name: str
    can_manage_team: bool


class TeamMemberRead(BaseModel):
    user_id: UUID
    email: str
    full_name: str
    member_role: str
    # "pending" = invited but hasn't opened the email link / set a password yet.
    status: MemberStatus
    invited_at: datetime | None = None
    last_sign_in_at: datetime | None = None
    is_current_user: bool = False


class InvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=200)
    member_role: MemberRole = "member"
