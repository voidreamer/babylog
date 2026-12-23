"""
Sign in with Google.

  1. The app calls POST /auth/google/start, keeps "state" and "verifier", and opens "url".
  2. Google sends the browser back to redirect_uri with a one-time code.
  3. The app checks "state" and calls POST /auth/google/finish, which trades the code for
     the Google profile and returns our own session token (see app/auth.py).

The verifier (PKCE) ties the code to the app that started, so a code seen by anyone else
is useless. Google only redirects to addresses registered for our client ID.
"""

import base64
import hashlib
import secrets
import uuid
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import create_session, hash_token, security
from ..config import get_settings
from ..database import get_db
from ..logging_config import get_logger
from ..models import AuthSession, Baby, User
from ..rate_limit import RATE_AUTH, RATE_WRITE, limiter
from ..schemas import GoogleLoginFinish, GoogleLoginStart, GoogleLoginStartResponse, LoginResponse

logger = get_logger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

NATIVE_CALLBACK = "heybub://callback"

DEV_CODE = "dev"
DEV_PROFILE = {"sub": "dev-google-user", "email": "dev@example.com", "email_verified": True}


def _require_google_config():
    settings = get_settings()
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured")
    return settings


def _fetch_google_profile(data: GoogleLoginFinish) -> dict:
    """Trade the one-time code for the Google profile of the person who signed in."""
    settings = _require_google_config()
    try:
        response = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": data.code,
                "code_verifier": data.verifier,
                "redirect_uri": data.redirect_uri,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
            },
            timeout=10,
        )
        if response.is_client_error:
            # invalid_grant: code expired or reused. Anything else is our configuration.
            logger.warning("Google rejected sign-in", extra={"error": response.text[:300]})
            raise HTTPException(status_code=400, detail="Sign-in expired. Please try again.")
        response.raise_for_status()

        profile = httpx.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {response.json()['access_token']}"},
            timeout=10,
        )
        profile.raise_for_status()
        return profile.json()
    except httpx.HTTPError as exc:
        logger.error("Could not reach Google", extra={"error": str(exc)})
        raise HTTPException(status_code=502, detail="Could not reach Google. Please try again.")


def _find_or_create_user(db: Session, google_sub: str, email: str) -> User:
    """Return the account for this Google user, creating it on first sign-in."""
    user = db.query(User).filter(User.google_sub == google_sub).first()

    # Accounts from before this login have no google_sub yet: match those once, by the
    # verified email. The newest is the one in use if older logins left several behind.
    if not user:
        user = (
            db.query(User)
            .filter(func.lower(User.email) == email, User.google_sub.is_(None))
            .order_by(User.id.desc())
            .first()
        )
    if not user:
        # Early accounts may exist only as the owner of a baby
        baby = db.query(Baby).filter(func.lower(Baby.owner_email) == email).order_by(Baby.id.desc()).first()
        if baby:
            owner = db.query(User).filter(User.user_id == baby.user_id).first()
            if not owner:
                user = User(user_id=baby.user_id)
            elif owner.google_sub is None:
                user = owner
    if not user:
        user = User(user_id=str(uuid.uuid4()))

    user.google_sub = google_sub
    user.email = email
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # The same person signed in twice at once and the other request got here first
        db.rollback()
        user = db.query(User).filter(User.google_sub == google_sub).one()
    return user


@router.post("/google/start", response_model=GoogleLoginStartResponse)
@limiter.limit(RATE_AUTH)
def start_google_login(request: Request, data: GoogleLoginStart):
    """Return the Google sign-in page to open, and the values to keep until it comes back."""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)

    if get_settings().dev_login:
        url = f"{data.redirect_uri}?{urlencode({'code': DEV_CODE, 'state': state})}"
        return GoogleLoginStartResponse(url=url, state=state, verifier=verifier)

    settings = _require_google_config()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {
        "client_id": settings.google_client_id,
        "redirect_uri": data.redirect_uri,
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return GoogleLoginStartResponse(url=f"{GOOGLE_AUTH_URL}?{urlencode(query)}", state=state, verifier=verifier)


@router.get("/google/native")
def google_native_callback(request: Request):
    """Pass Google's answer on to the phone app. Google only redirects to https addresses."""
    answer = {k: v for k, v in request.query_params.items() if k in ("code", "state", "error")}
    return RedirectResponse(f"{NATIVE_CALLBACK}?{urlencode(answer)}", status_code=status.HTTP_302_FOUND)


@router.post("/google/finish", response_model=LoginResponse)
@limiter.limit(RATE_AUTH)
def finish_google_login(request: Request, data: GoogleLoginFinish, db: Session = Depends(get_db)):
    """Trade Google's one-time code for a HeyBub session."""
    if get_settings().dev_login and data.code == DEV_CODE:
        profile = DEV_PROFILE
    else:
        profile = _fetch_google_profile(data)

    # Babies are shared by email, so an unverified one could open someone else's data
    if not profile.get("email") or profile.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="This Google account has no verified email")

    user = _find_or_create_user(db, profile["sub"], profile["email"].lower().strip())
    token = create_session(db, user.user_id)
    db.commit()
    logger.info("Signed in", extra={"user_id": user.user_id})
    return LoginResponse(token=token, user={"id": user.user_id, "email": user.email})


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RATE_WRITE)
def logout(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    """End this session. Succeeds even if it had already ended."""
    db.query(AuthSession).filter(AuthSession.token_hash == hash_token(credentials.credentials)).delete()
    db.commit()
    return None
