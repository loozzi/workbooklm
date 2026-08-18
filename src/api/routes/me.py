# /src/api/routes/me.py

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from api.auth import CurrentUser
from api.errors import ErrorResponse
from models.user import UserRole

router = APIRouter(tags=["identity"])


class CurrentUserResponse(BaseModel):
    """The caller's own profile.

    `firebase_uid` is deliberately absent: it is an internal join key, and a client
    that never sees it cannot come to depend on the identity provider.

    A notebook count belongs here per the API contract and lands with Phase 2, when
    the notebooks table exists.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str | None
    photo_url: str | None
    role: UserRole
    is_active: bool
    auth_providers: list[str]
    created_at: datetime
    last_seen_at: datetime | None


@router.get(
    "/me",
    response_model=CurrentUserResponse,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="The signed-in user",
)
async def me(user: CurrentUser) -> CurrentUserResponse:
    """Also the endpoint that provisions a user on their first ever request — there
    is no registration endpoint, so first sign-in is the first authenticated call."""
    return CurrentUserResponse.model_validate(user)
