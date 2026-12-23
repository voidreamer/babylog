"""
Tests for baby profile photos.
"""

import pytest
from conftest import TestingSessionLocal

from app.models import Baby, BabyPhoto
from app.routers.photos import MAX_PHOTO_BYTES

JPEG = b"\xff\xd8\xff\xe0" + b"photo"


@pytest.fixture
def baby_id(client, auth_headers, sample_baby_data):
    return client.post("/babies/", json=sample_baby_data, headers=auth_headers).json()["id"]


@pytest.fixture
def upload(client, auth_headers, baby_id):
    def _upload(data=JPEG, baby_id=baby_id, headers=None):
        headers = {**(auth_headers if headers is None else headers), "Content-Type": "image/jpeg"}
        return client.post(f"/photos/?baby_id={baby_id}", content=data, headers=headers)

    return _upload


def test_upload_and_show(client, upload):
    response = upload()
    assert response.status_code == 201
    photo = client.get(response.json()["path"])  # As <img> would: not signed in
    assert photo.content == JPEG
    assert photo.headers["content-type"] == "image/jpeg"
    assert "immutable" in photo.headers["cache-control"]
    assert client.get("/photos/nope.jpg").status_code == 404


def test_photo_on_show_is_kept_until_replaced(client, auth_headers, upload, baby_id):
    first = upload().json()["path"]
    url = f"https://api.example.com/api{first}"
    client.put(f"/babies/{baby_id}", json={"profile_photo_url": url}, headers=auth_headers)

    unused = upload(JPEG + b"2").json()["path"]
    assert client.get(first).status_code == 200
    third = upload(JPEG + b"3").json()["path"]
    assert [client.get(p).status_code for p in (first, unused, third)] == [200, 404, 200]


def test_refuses_bad_uploads(client, upload, test_db):
    assert upload(b"<html>").status_code == 415
    assert upload(b"").status_code == 415
    assert upload(JPEG + b"x" * MAX_PHOTO_BYTES).status_code == 413
    assert upload(headers={}).status_code in (401, 403)
    with TestingSessionLocal() as db:
        assert db.query(BabyPhoto).count() == 0


def test_only_the_owner_can_upload(upload, baby_id):
    with TestingSessionLocal() as db:
        db.get(Baby, baby_id).user_id = "someone-else"
        db.commit()
    assert upload().status_code == 404


def test_deleted_with_the_baby(client, auth_headers, upload, baby_id):
    path = upload().json()["path"]
    assert client.delete(f"/babies/{baby_id}", headers=auth_headers).status_code == 204
    assert client.get(path).status_code == 404
