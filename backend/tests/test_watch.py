"""
Tests for smartwatch pairing and sleep endpoints.
"""

import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import TestingSessionLocal
from jose import jwt

from app import auth
from app.auth import get_current_user
from app.main import app
from app.models import Baby, WatchDevice

MINUTE = 60
HOUR = 60 * MINUTE


@pytest.fixture
def now():
    return int(time.time())


@pytest.fixture
def login_as(client):
    """Switch which HeyBub user is signed in."""

    def _login(user_id):
        app.dependency_overrides[get_current_user] = lambda: {"sub": user_id, "email": f"{user_id}@example.com"}

    _login("parent")
    return _login


@pytest.fixture
def baby_id(client, login_as, auth_headers, sample_baby_data):
    return client.post("/babies/", json=sample_baby_data, headers=auth_headers).json()["id"]


@pytest.fixture
def pair(client, auth_headers, login_as):
    """Pair a watch as the signed-in user and return its request headers."""

    def _pair(baby_id):
        started = client.post("/watch/pair").json()
        confirmed = client.post(
            "/watch/pair/confirm", json={"code": started["code"], "baby_id": baby_id}, headers=auth_headers
        )
        assert confirmed.status_code == 200
        return {"Authorization": f"Bearer {started['token']}"}

    return _pair


@pytest.fixture
def watch(pair, baby_id):
    return pair(baby_id)


@pytest.fixture
def get_sleeps(client, auth_headers, baby_id):
    return lambda: client.get(f"/sleeps/?baby_id={baby_id}", headers=auth_headers).json()


def iso(epoch):
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestPairing:
    def test_watch_waits_until_code_is_confirmed(self, client, auth_headers, baby_id, sample_baby_data):
        started = client.post("/watch/pair")
        assert started.status_code == 201
        token, code = started.json()["token"], started.json()["code"]
        assert started.json()["expires_in"] == 600
        watch = {"Authorization": f"Bearer {token}"}

        assert client.get("/watch/sleep", headers=watch).json()["paired"] is False
        assert client.post("/watch/sleep/start", json={"at": int(time.time())}, headers=watch).status_code == 409

        # People type codes in lower case and with a gap
        typed = f"{code[:3]} {code[3:]}".lower()
        confirmed = client.post("/watch/pair/confirm", json={"code": typed, "baby_id": baby_id}, headers=auth_headers)
        assert confirmed.status_code == 200
        assert confirmed.json()["baby_name"] == sample_baby_data["name"]

        state = client.get("/watch/sleep", headers=watch).json()
        assert state == {
            "paired": True,
            "baby_name": sample_baby_data["name"],
            "sleeping": False,
            "since": None,
            "changed": False,
        }

    def test_code_works_once(self, client, auth_headers, baby_id):
        body = {"code": client.post("/watch/pair").json()["code"], "baby_id": baby_id}
        assert client.post("/watch/pair/confirm", json=body, headers=auth_headers).status_code == 200
        assert client.post("/watch/pair/confirm", json=body, headers=auth_headers).status_code == 404

    def test_expired_code(self, client, auth_headers, baby_id):
        started = client.post("/watch/pair").json()
        with TestingSessionLocal() as db:
            db.query(WatchDevice).update({"code_expires_at": datetime(2020, 1, 1)})
            db.commit()

        body = {"code": started["code"], "baby_id": baby_id}
        assert client.post("/watch/pair/confirm", json=body, headers=auth_headers).status_code == 404
        watch = {"Authorization": f"Bearer {started['token']}"}
        assert client.get("/watch/sleep", headers=watch).status_code == 401

        # The next pairing clears it out
        client.post("/watch/pair")
        with TestingSessionLocal() as db:
            assert db.query(WatchDevice).count() == 1

    def test_paired_watch_outlives_its_code(self, client, watch):
        with TestingSessionLocal() as db:
            db.query(WatchDevice).update({"code_expires_at": datetime(2020, 1, 1)})
            db.commit()
        client.post("/watch/pair")
        assert client.get("/watch/sleep", headers=watch).json()["paired"] is True

    def test_token_is_not_stored(self, client):
        token = client.post("/watch/pair").json()["token"]
        with TestingSessionLocal() as db:
            assert db.query(WatchDevice).one().token_hash != token

    def test_unpair(self, client, auth_headers, login_as, watch, baby_id):
        devices = client.get("/watch/devices", headers=auth_headers).json()
        assert [d["baby_id"] for d in devices] == [baby_id]
        url = f"/watch/devices/{devices[0]['id']}"

        login_as("stranger")
        assert client.get("/watch/devices", headers=auth_headers).json() == []
        assert client.delete(url, headers=auth_headers).status_code == 404

        login_as("parent")
        assert client.delete(url, headers=auth_headers).status_code == 204
        assert client.get("/watch/sleep", headers=watch).status_code == 401


class TestAccess:
    def test_cannot_pair_to_a_strangers_baby(self, client, auth_headers, login_as, baby_id):
        login_as("stranger")
        code = client.post("/watch/pair").json()["code"]
        response = client.post("/watch/pair/confirm", json={"code": code, "baby_id": baby_id}, headers=auth_headers)
        assert response.status_code == 404

    def test_watch_follows_caregiver_access(self, client, auth_headers, login_as, pair, baby_id, now):
        share = {"email": "nanny@example.com", "role": "caregiver"}
        assert client.post(f"/babies/{baby_id}/share", json=share, headers=auth_headers).status_code == 200
        login_as("nanny")
        nanny_watch = pair(baby_id)
        assert client.post("/watch/sleep/start", json={"at": now}, headers=nanny_watch).status_code == 200

        login_as("parent")
        with TestingSessionLocal() as db:
            db.get(Baby, baby_id).shared_with = [{"email": "nanny@example.com", "role": "viewer"}]
            db.commit()
        assert client.get("/watch/sleep", headers=nanny_watch).json()["sleeping"] is True
        assert client.post("/watch/sleep/end", json={"at": now}, headers=nanny_watch).status_code == 403

        with TestingSessionLocal() as db:
            db.get(Baby, baby_id).shared_with = []
            db.commit()
        assert client.get("/watch/sleep", headers=nanny_watch).status_code == 404

    def test_tokens_are_not_interchangeable(self, client, watch, baby_id, monkeypatch):
        """A watch token opens nothing else, and a login token doesn't open the watch endpoints."""
        app.dependency_overrides.pop(get_current_user)
        monkeypatch.setattr(auth.settings, "supabase_jwt_secret", "test-secret")
        claims = {"sub": "parent", "email": "parent@example.com", "aud": "authenticated"}
        login = {"Authorization": f"Bearer {jwt.encode(claims, 'test-secret', algorithm='HS256')}"}

        assert client.get("/babies/", headers=login).status_code == 200
        assert client.get("/watch/sleep", headers=login).status_code == 401

        assert client.get("/watch/sleep", headers=watch).status_code == 200
        for path in ("/babies/", f"/sleeps/?baby_id={baby_id}", "/watch/devices"):
            assert client.get(path, headers=watch).status_code == 401

    def test_deleting_baby_or_account_removes_watches(self, client, auth_headers, login_as, pair, baby_id):
        own_watch = pair(baby_id)
        share = {"email": "nanny@example.com", "role": "caregiver"}
        client.post(f"/babies/{baby_id}/share", json=share, headers=auth_headers)
        login_as("nanny")
        nanny_watch = pair(baby_id)

        assert client.delete("/users/me", headers=auth_headers).status_code == 200
        assert client.get("/watch/sleep", headers=nanny_watch).status_code == 401
        assert client.get("/watch/sleep", headers=own_watch).status_code == 200

        login_as("parent")
        assert client.delete(f"/babies/{baby_id}", headers=auth_headers).status_code == 204
        assert client.get("/watch/sleep", headers=own_watch).status_code == 401


class TestSleep:
    def test_start_and_end(self, client, watch, get_sleeps, now):
        start, end = now - HOUR, now - 10 * MINUTE

        state = client.post("/watch/sleep/start", json={"at": start}, headers=watch).json()
        assert (state["sleeping"], state["since"], state["changed"]) == (True, start, True)
        assert client.get("/watch/sleep", headers=watch).json()["since"] == start

        state = client.post("/watch/sleep/end", json={"at": end}, headers=watch).json()
        assert (state["sleeping"], state["since"], state["changed"]) == (False, end, True)

        [sleep] = get_sleeps()
        assert (sleep["start_time"], sleep["end_time"]) == (iso(start), iso(end))
        assert sleep["duration_minutes"] == 50

    def test_replaying_every_request_changes_nothing(self, client, watch, get_sleeps, now):
        start, end = {"at": now - HOUR}, {"at": now - 10 * MINUTE}
        client.post("/watch/sleep/start", json=start, headers=watch)
        assert client.post("/watch/sleep/start", json=start, headers=watch).json()["changed"] is False
        client.post("/watch/sleep/end", json=end, headers=watch)
        assert client.post("/watch/sleep/end", json=end, headers=watch).json()["changed"] is False

        # A late retry of the start must not reopen the finished sleep
        state = client.post("/watch/sleep/start", json=start, headers=watch).json()
        assert (state["sleeping"], state["changed"]) == (False, False)
        assert len(get_sleeps()) == 1

    def test_late_end_does_not_end_a_newer_sleep(self, client, watch, get_sleeps, now):
        client.post("/watch/sleep/start", json={"at": now - 10 * MINUTE}, headers=watch)
        state = client.post("/watch/sleep/end", json={"at": now - HOUR}, headers=watch).json()
        assert (state["sleeping"], state["changed"]) == (True, False)

    def test_end_while_awake(self, client, watch, get_sleeps, now):
        state = client.post("/watch/sleep/end", json={"at": now}, headers=watch).json()
        assert (state["sleeping"], state["changed"]) == (False, False)
        assert get_sleeps() == []

    def test_phone_and_watch_share_one_sleep(self, client, auth_headers, watch, baby_id, get_sleeps, now):
        client.post("/watch/sleep/start", json={"at": now - HOUR}, headers=watch)

        # The partner presses start on the phone too, then ends it there
        body = {"baby_id": baby_id, "start_time": iso(now)}
        response = client.post("/sleeps/", json=body, headers=auth_headers)
        assert response.status_code == 200
        [sleep] = get_sleeps()
        assert response.json()["id"] == sleep["id"]
        assert sleep["start_time"] == iso(now - HOUR)

        client.post(f"/sleeps/{sleep['id']}/end", headers=auth_headers)
        assert client.get("/watch/sleep", headers=watch).json()["sleeping"] is False

    def test_phone_can_log_a_past_nap_during_a_sleep(self, client, auth_headers, watch, baby_id, get_sleeps, now):
        client.post("/watch/sleep/start", json={"at": now}, headers=watch)
        body = {"baby_id": baby_id, "start_time": iso(now - 3 * HOUR), "end_time": iso(now - 2 * HOUR)}
        assert client.post("/sleeps/", json=body, headers=auth_headers).status_code == 201
        assert len(get_sleeps()) == 2

    def test_clock_limits(self, client, watch, now):
        for at in (now + HOUR, now - timedelta(days=8).total_seconds(), 0, 10**15):
            response = client.post("/watch/sleep/start", json={"at": int(at)}, headers=watch)
            assert response.status_code == 422, at

        # A watch slightly ahead of the server must not log a sleep in the future
        state = client.post("/watch/sleep/start", json={"at": now + 2 * MINUTE}, headers=watch).json()
        assert state["changed"] is True
        assert state["since"] <= int(time.time())

    def test_status_is_never_cached(self, client, watch):
        assert client.get("/watch/sleep", headers=watch).headers["Cache-Control"] == "no-store"
