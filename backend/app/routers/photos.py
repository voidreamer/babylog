"""
Baby profile photos, stored in the database (they are resized to about 50 KB first).

Photo addresses are public, because <img> can't send a login, but contain a random key.
"""

import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from ..auth import get_user_id
from ..database import get_db
from ..models import Baby, BabyPhoto
from ..rate_limit import RATE_WRITE, limiter
from ..schemas import PhotoUploadResponse

router = APIRouter(prefix="/photos", tags=["photos"])

MAX_PHOTO_BYTES = 1024 * 1024


async def _read_photo(request: Request, user_id: str = Depends(get_user_id)) -> bytes:
    """Read the body, giving up as soon as it is too large. Signed-in users only."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(status_code=413, detail="Photo is too large")
    if not data.startswith(b"\xff\xd8\xff"):
        raise HTTPException(status_code=415, detail="Photo must be a JPEG")
    return bytes(data)


@router.post("/", response_model=PhotoUploadResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(RATE_WRITE)
def upload_photo(
    request: Request,
    baby_id: int,
    data: bytes = Depends(_read_photo),
    user_id: str = Depends(get_user_id),
    db: Session = Depends(get_db),
):
    """Store a JPEG and return its path. The app then saves the address on the baby."""
    baby = db.query(Baby).filter(Baby.id == baby_id, Baby.user_id == user_id).first()
    if not baby:
        raise HTTPException(status_code=404, detail="Baby not found or you don't have permission")

    # Drop earlier photos, except the one on show until the app switches to the new one
    for photo_id, key in db.query(BabyPhoto.id, BabyPhoto.key).filter(BabyPhoto.baby_id == baby.id).all():
        if key not in (baby.profile_photo_url or ""):
            db.query(BabyPhoto).filter(BabyPhoto.id == photo_id).delete()

    photo = BabyPhoto(key=secrets.token_urlsafe(24), baby_id=baby.id, data=data)
    db.add(photo)
    db.commit()
    return PhotoUploadResponse(path=f"/photos/{photo.key}.jpg")


@router.get("/{key}.jpg")
def get_photo(key: str, db: Session = Depends(get_db)):
    """Serve a photo."""
    row = db.query(BabyPhoto.data).filter(BabyPhoto.key == key).first()
    if not row:
        raise HTTPException(status_code=404, detail="Photo not found")
    return Response(
        content=row.data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"},
    )
