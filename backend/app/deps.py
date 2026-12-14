"""FastAPI dependencies for auth & database."""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import time

from app.auth import decode_access_claims
from app.database import get_db
from app.models.user import User
from app.models.auth_session import AuthSession

bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    claims = decode_access_claims(credentials.credentials) if credentials else None
    identity = None
    if claims:
        result = await db.execute(
            select(AuthSession.expires_at, User)
            .select_from(AuthSession)
            .outerjoin(User, User.id == AuthSession.user_id)
            .where(AuthSession.id == claims["sid"], AuthSession.user_id == claims["sub"])
        )
        identity = result.one_or_none()
    if identity is None or identity.expires_at <= time.time():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效或已过期的 Token",
        )
    _, user = identity
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在",
        )
    return user
