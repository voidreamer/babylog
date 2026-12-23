"""
Smartwatch pairing and sleep endpoints (Garmin Connect IQ).

Pairing:
  1. The watch calls POST /watch/pair, stores the token and shows the code.
  2. A signed-in user enters the code in HeyBub: POST /watch/pair/confirm.
  3. The watch polls GET /watch/sleep until "paired" is true.

The token is issued up front and is useless until step 2, so a response lost over
Bluetooth can't leave a watch half paired. It opens only the /watch/sleep endpoints.
A 401 there always means the same thing: start pairing again.

Times are epoch seconds because Monkey C has no date parser. The watch sends when the
button was pressed, so presses made out of range can be replayed later, in order.
Replaying one twice is safe.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from ..auth import get_current_user, get_user_email, security
from ..database import get_db
from ..logging_config import get_logger
from ..models import Baby, Sleep, WatchDevice
from ..rate_limit import RATE_AUTH, RATE_READ, RATE_WRITE, limiter
from ..schemas import (
    WatchDeviceResponse,
    WatchPairConfirm,
    WatchPairResponse,
    WatchSleepEvent,
    WatchSleepState,
)
from .utils import get_active_sleep, require_write_access, verify_baby_access

logger = get_logger(__name__)

router = APIRouter(prefix="/watch", tags=["watch"])

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # No 0/O or 1/I/L
CODE_LENGTH = 6
CODE_TTL = timedelta(minutes=10)

MAX_CLOCK_SKEW = timedelta(minutes=5)
MAX_EVENT_AGE = timedelta(days=7)


def _now() -> datetime:
    """Current time as naive UTC, which is how the database stores it."""
    return datetime.now(UTC).replace(tzinfo=None)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def get_watch_device(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> WatchDevice:
    """Authenticate a watch by its own token (not a user login)."""
    device = db.query(WatchDevice).filter(WatchDevice.token_hash == _hash_token(credentials.credentials)).first()
    if not device or (device.user_id is None and device.code_expires_at <= _now()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Watch is not paired")
    return device


def _get_baby_for_logging(db: Session, device: WatchDevice) -> Baby:
    """Return the watch's baby, re-checking that its user may still log for them."""
    if device.user_id is None:
        raise HTTPException(status_code=409, detail="Pairing has not been confirmed yet")
    baby, role = verify_baby_access(db, device.baby_id, device.user_id, device.user_email)
    require_write_access(role)
    return baby


def _parse_event_time(event: WatchSleepEvent) -> datetime:
    now = _now()
    age = now.replace(tzinfo=UTC).timestamp() - event.at
    if age < -MAX_CLOCK_SKEW.total_seconds() or age > MAX_EVENT_AGE.total_seconds():
        raise HTTPException(status_code=422, detail="Time is in the future or more than 7 days old")
    return min(datetime.fromtimestamp(event.at, UTC).replace(tzinfo=None), now)


def _sleep_state(db: Session, baby: Baby, changed: bool = False) -> WatchSleepState:
    active = get_active_sleep(db, baby.id)
    if active:
        since = active.start_time
    else:
        last = (
            db.query(Sleep.end_time)
            .filter(Sleep.baby_id == baby.id, Sleep.end_time.is_not(None))
            .order_by(Sleep.end_time.desc())
            .first()
        )
        since = last.end_time if last else None

    return WatchSleepState(
        paired=True,
        baby_name=baby.name,
        sleeping=active is not None,
        since=int(since.replace(tzinfo=UTC).timestamp()) if since else None,
        changed=changed,
    )


# ============================================================================
# Pairing
# ============================================================================


@router.post("/pair", response_model=WatchPairResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(RATE_AUTH)
def start_pairing(request: Request, db: Session = Depends(get_db)):
    """Issue a watch its token and the code to show. No login: nothing is linked yet."""
    now = _now()
    db.query(WatchDevice).filter(WatchDevice.user_id.is_(None), WatchDevice.code_expires_at <= now).delete()

    token = secrets.token_urlsafe(32)
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    while db.query(WatchDevice.id).filter(WatchDevice.code == code).first():
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))

    db.add(WatchDevice(token_hash=_hash_token(token), code=code, code_expires_at=now + CODE_TTL))
    db.commit()
    return WatchPairResponse(token=token, code=code, expires_in=int(CODE_TTL.total_seconds()))


@router.post("/pair/confirm", response_model=WatchDeviceResponse)
@limiter.limit(RATE_AUTH)
def confirm_pairing(
    request: Request,
    data: WatchPairConfirm,
    user: dict = Depends(get_current_user),
    user_email: str = Depends(get_user_email),
    db: Session = Depends(get_db),
):
    """Link the watch showing this code to the current user and one of their babies."""
    user_id = user.get("sub")
    baby, role = verify_baby_access(db, data.baby_id, user_id, user_email)
    require_write_access(role)

    code = data.code.upper().replace(" ", "").replace("-", "")
    device = (
        db.query(WatchDevice)
        .filter(WatchDevice.code == code, WatchDevice.user_id.is_(None), WatchDevice.code_expires_at > _now())
        .first()
    )
    if not device:
        raise HTTPException(status_code=404, detail="Code not found or expired")

    device.user_id = user_id
    device.user_email = user_email
    device.baby_id = baby.id
    device.linked_at = _now()
    device.code = None
    db.commit()
    logger.info("Watch paired", extra={"user_id": user_id, "baby_id": baby.id, "watch_id": device.id})
    return WatchDeviceResponse(id=device.id, baby_id=baby.id, baby_name=baby.name, linked_at=device.linked_at)


@router.get("/devices", response_model=list[WatchDeviceResponse])
@limiter.limit(RATE_READ)
def get_devices(request: Request, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """List the current user's paired watches."""
    rows = (
        db.query(WatchDevice, Baby.name)
        .join(Baby)
        .filter(WatchDevice.user_id == user.get("sub"))
        .order_by(WatchDevice.linked_at.desc())
        .all()
    )
    return [
        WatchDeviceResponse(id=device.id, baby_id=device.baby_id, baby_name=baby_name, linked_at=device.linked_at)
        for device, baby_name in rows
    ]


@router.delete("/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(RATE_WRITE)
def delete_device(
    request: Request, device_id: int, user: dict = Depends(get_current_user), db: Session = Depends(get_db)
):
    """Unpair a watch. Its token stops working immediately."""
    user_id = user.get("sub")
    device = db.query(WatchDevice).filter(WatchDevice.id == device_id, WatchDevice.user_id == user_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Watch not found")

    db.delete(device)
    db.commit()
    logger.info("Watch unpaired", extra={"user_id": user_id, "watch_id": device_id})
    return None


# ============================================================================
# Sleep (called by the watch)
# ============================================================================


@router.get("/sleep", response_model=WatchSleepState)
@limiter.limit(RATE_READ)
def get_sleep_state(request: Request, device: WatchDevice = Depends(get_watch_device), db: Session = Depends(get_db)):
    """Whether the baby is asleep, and since when."""
    if device.user_id is None:
        return WatchSleepState(paired=False)
    baby, _ = verify_baby_access(db, device.baby_id, device.user_id, device.user_email)
    return _sleep_state(db, baby)


@router.post("/sleep/start", response_model=WatchSleepState)
@limiter.limit(RATE_WRITE)
def start_sleep(
    request: Request,
    event: WatchSleepEvent,
    device: WatchDevice = Depends(get_watch_device),
    db: Session = Depends(get_db),
):
    """Start a sleep. Does nothing if one is in progress or already covers that time."""
    baby = _get_baby_for_logging(db, device)
    at = _parse_event_time(event)

    if get_active_sleep(db, baby.id, lock=True):
        return _sleep_state(db, baby)

    # A replayed start whose sleep has since been ended must not open it again
    already_logged = (
        db.query(Sleep.id).filter(Sleep.baby_id == baby.id, Sleep.start_time <= at, Sleep.end_time > at).first()
    )
    if already_logged:
        return _sleep_state(db, baby)

    sleep = Sleep(baby_id=baby.id, start_time=at)
    db.add(sleep)
    db.commit()
    logger.info("Sleep started via watch", extra={"baby_id": baby.id, "sleep_id": sleep.id})
    return _sleep_state(db, baby, changed=True)


@router.post("/sleep/end", response_model=WatchSleepState)
@limiter.limit(RATE_WRITE)
def end_sleep(
    request: Request,
    event: WatchSleepEvent,
    device: WatchDevice = Depends(get_watch_device),
    db: Session = Depends(get_db),
):
    """End the sleep in progress. Does nothing if there is none, or it began after that time."""
    baby = _get_baby_for_logging(db, device)
    at = _parse_event_time(event)

    active = get_active_sleep(db, baby.id, lock=True)
    if not active or active.start_time >= at:
        return _sleep_state(db, baby)

    active.end_time = at
    db.commit()
    logger.info("Sleep ended via watch", extra={"baby_id": baby.id, "sleep_id": active.id})
    return _sleep_state(db, baby, changed=True)
