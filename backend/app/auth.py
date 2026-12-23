"""
Sessions for signed-in users. Signing in itself happens in routers/auth.py.

A session is a random token that the app sends as "Authorization: Bearer ...". Only its
hash is stored. There is no signing key that could leak, and deleting the row signs the
device out immediately.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .database import get_db
from .models import AuthSession, User

security = HTTPBearer()

# Counted from the last use, so nobody who opens the app is ever signed out by it
SESSION_TTL = timedelta(days=90)


def utc_now_naive() -> datetime:
    """Current time as naive UTC, which is how the database stores it."""
    return datetime.now(UTC).replace(tzinfo=None)


def hash_token(token: str) -> str:
    """Tokens are long and random, so a plain hash is enough (no salt or slow hashing)."""
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user_id: str) -> str:
    """Add a session and return its token. The caller commits."""
    now = utc_now_naive()
    db.query(AuthSession).filter(AuthSession.expires_at <= now).delete()
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(token_hash=hash_token(token), user_id=user_id, expires_at=now + SESSION_TTL))
    return token


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> dict:
    """Dependency to get the signed-in user as {"sub": user id, "email": email}."""
    now = utc_now_naive()
    row = (
        db.query(AuthSession, User.email)
        .join(User, User.user_id == AuthSession.user_id)
        .filter(AuthSession.token_hash == hash_token(credentials.credentials), AuthSession.expires_at > now)
        .first()
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")

    session, email = row
    user = {"sub": session.user_id, "email": email}
    # Extend at most once a day, to avoid a write on every request
    if session.expires_at < now + SESSION_TTL - timedelta(days=1):
        session.expires_at = now + SESSION_TTL
        db.commit()

    request.state.user_id = user["sub"]  # For the request log
    return user


def get_user_id(user: dict = Depends(get_current_user)) -> str:
    """Extract the user ID."""
    return user.get("sub")


def get_user_email(user: dict = Depends(get_current_user)) -> str:
    """Extract the user's email, normalized for matching shared babies."""
    return (user.get("email") or "").lower().strip()
