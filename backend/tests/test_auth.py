"""
Tests for Google sign-in and sessions. Google itself is faked at the HTTP level.
"""

import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import TestingSessionLocal
from pydantic import ValidationError

from app.auth import SESSION_TTL, utc_now_naive
from app.config import Settings, get_settings
from app.models import AuthSession, Baby, User
from app.routers import auth as auth_router

CALLBACK = "https://app.example.com/callback"


@pytest.fixture
def google(monkeypatch):
    """A stand-in for Google. Set .profile to choose who signs in; .requests records the exchanges."""

    class Google:
        profile = {"sub": "g-1", "email": "Parent@Example.com", "email_verified": True}
        token_status = 200
        requests = []

    fake = Google()
    fake.requests = []

    def post(url, data, timeout):
        assert url == auth_router.GOOGLE_TOKEN_URL
        fake.requests.append(data)
        body = {"access_token": "at"} if fake.token_status == 200 else {"error": "invalid_grant"}
        return httpx.Response(fake.token_status, json=body, request=httpx.Request("POST", url))

    def get(url, headers, timeout):
        assert url == auth_router.GOOGLE_USERINFO_URL
        assert headers == {"Authorization": "Bearer at"}
        return httpx.Response(200, json=fake.profile, request=httpx.Request("GET", url))

    monkeypatch.setattr(auth_router.httpx, "post", post)
    monkeypatch.setattr(auth_router.httpx, "get", get)
    return fake


@pytest.fixture
def sign_in(client, google):
    def _sign_in(**profile):
        google.profile = {**google.profile, **profile}
        return client.post("/auth/google/finish", json={"code": "c", "verifier": "v", "redirect_uri": CALLBACK})

    return _sign_in


def bearer(response):
    return {"Authorization": f"Bearer {response.json()['token']}"}


class TestGoogleSignIn:
    def test_start_builds_the_google_address(self, client):
        started = client.post("/auth/google/start", json={"redirect_uri": CALLBACK}).json()
        url = urlparse(started["url"])
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert url.netloc == "accounts.google.com"
        assert query["client_id"] == "test-client-id"
        assert query["redirect_uri"] == CALLBACK
        assert query["scope"] == "openid email"
        assert query["state"] == started["state"]
        digest = hashlib.sha256(started["verifier"].encode()).digest()
        assert query["code_challenge"] == base64.urlsafe_b64encode(digest).decode().rstrip("=")
        assert 43 <= len(started["verifier"]) <= 128  # Required by the PKCE standard
        assert "test-client-secret" not in str(started)

    def test_new_user(self, client, google, sign_in, sample_baby_data):
        response = sign_in()
        assert response.status_code == 200
        assert response.json()["user"]["email"] == "parent@example.com"
        assert google.requests[0]["code_verifier"] == "v"
        assert google.requests[0]["redirect_uri"] == CALLBACK

        baby = client.post("/babies/", json=sample_baby_data, headers=bearer(response))
        assert baby.status_code == 201

        # Signing in again, elsewhere, finds the same account
        again = sign_in()
        assert again.json()["user"] == response.json()["user"]
        assert again.json()["token"] != response.json()["token"]
        assert [b["id"] for b in client.get("/babies/", headers=bearer(again)).json()] == [baby.json()["id"]]

    def test_account_survives_an_email_change(self, sign_in):
        first = sign_in().json()["user"]
        second = sign_in(email="new@example.com").json()["user"]
        assert second == {"id": first["id"], "email": "new@example.com"}

    def test_unverified_email_is_refused(self, sign_in):
        assert sign_in(email_verified=False).status_code == 403
        assert sign_in(email_verified="false").status_code == 403
        assert sign_in(email=None, email_verified=True).status_code == 403

    def test_expired_code(self, google, sign_in):
        google.token_status = 400
        assert sign_in().status_code == 400

    def test_google_unreachable(self, sign_in, monkeypatch):
        def fail(*args, **kwargs):
            raise httpx.ConnectTimeout("timeout")

        monkeypatch.setattr(auth_router.httpx, "post", fail)
        assert sign_in().status_code == 502

    def test_not_configured(self, client, sign_in, monkeypatch):
        monkeypatch.setattr(get_settings(), "google_client_secret", "")
        assert client.post("/auth/google/start", json={"redirect_uri": CALLBACK}).status_code == 503
        assert sign_in().status_code == 503

    def test_phone_app_callback(self, client):
        response = client.get("/auth/google/native?code=4/abc&state=s&scope=x", follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"] == "heybub://callback?code=4%2Fabc&state=s"


class TestExistingAccounts:
    """Accounts created with the previous login must keep their babies."""

    def add(self, *rows):
        with TestingSessionLocal() as db:
            db.add_all(rows)
            db.commit()

    def test_matched_by_email(self, client, sign_in):
        self.add(User(user_id="old-id", email="Parent@example.com"), Baby(user_id="old-id", name="Mia"))
        response = sign_in()
        assert response.json()["user"]["id"] == "old-id"
        assert [b["name"] for b in client.get("/babies/", headers=bearer(response)).json()] == ["Mia"]

    def test_newest_account_wins(self, sign_in):
        self.add(User(user_id="cognito-id", email="parent@example.com"))
        self.add(User(user_id="supabase-id", email="parent@example.com"))
        assert sign_in().json()["user"]["id"] == "supabase-id"
        assert sign_in().json()["user"]["id"] == "supabase-id"

    def test_known_only_as_baby_owner(self, client, sign_in):
        self.add(Baby(user_id="old-id", owner_email="parent@example.com", name="Mia"))
        assert sign_in().json()["user"]["id"] == "old-id"

    def test_owner_without_an_email_on_file(self, sign_in):
        self.add(User(user_id="old-id"), Baby(user_id="old-id", owner_email="parent@example.com", name="Mia"))
        assert sign_in().json()["user"]["id"] == "old-id"

    def test_linked_account_cannot_be_taken_by_email(self, client, sign_in):
        """Someone who later gets the same address with another Google account starts fresh."""
        self.add(Baby(user_id="old-id", owner_email="parent@example.com", name="Mia"))
        assert sign_in().json()["user"]["id"] == "old-id"
        other = sign_in(sub="g-2")
        assert other.json()["user"]["id"] != "old-id"
        assert client.get("/babies/", headers=bearer(other)).json() == []


class TestSessions:
    def test_requires_a_valid_token(self, client, test_db):
        assert client.get("/babies/").status_code in (401, 403)
        assert client.get("/babies/", headers={"Authorization": "Bearer nope"}).status_code == 401

    def test_token_is_not_stored(self, sign_in):
        token = sign_in().json()["token"]
        with TestingSessionLocal() as db:
            assert db.query(AuthSession).one().token_hash != token

    def test_logout_ends_only_this_session(self, client, sign_in):
        phone, laptop = bearer(sign_in()), bearer(sign_in())
        assert client.post("/auth/logout", headers=phone).status_code == 204
        assert client.post("/auth/logout", headers=phone).status_code == 204
        assert client.get("/babies/", headers=phone).status_code == 401
        assert client.get("/babies/", headers=laptop).status_code == 200

    def test_expires_90_days_after_last_use(self, client, sign_in):
        headers = bearer(sign_in())

        def set_expiry(delta):
            with TestingSessionLocal() as db:
                db.query(AuthSession).update({"expires_at": utc_now_naive() + delta})
                db.commit()

        set_expiry(timedelta(days=1))
        assert client.get("/babies/", headers=headers).status_code == 200
        with TestingSessionLocal() as db:
            assert db.query(AuthSession).one().expires_at > utc_now_naive() + SESSION_TTL - timedelta(minutes=1)

        set_expiry(timedelta(seconds=-1))
        assert client.get("/babies/", headers=headers).status_code == 401
        sign_in()
        with TestingSessionLocal() as db:
            assert db.query(AuthSession).count() == 1

    def test_deleting_the_account_signs_out_everywhere(self, client, sign_in):
        phone, laptop = bearer(sign_in()), bearer(sign_in())
        assert client.delete("/users/me", headers=phone).status_code == 200
        assert client.get("/babies/", headers=laptop).status_code == 401
        with TestingSessionLocal() as db:
            assert db.query(User).count() == 0


class TestDevLogin:
    def test_signs_in_without_google(self, client, monkeypatch):
        monkeypatch.setattr(get_settings(), "dev_login", True)
        started = client.post("/auth/google/start", json={"redirect_uri": CALLBACK}).json()
        assert started["url"] == f"{CALLBACK}?code=dev&state={started['state']}"
        body = {"code": "dev", "verifier": started["verifier"], "redirect_uri": CALLBACK}
        assert client.post("/auth/google/finish", json=body).json()["user"]["email"] == "dev@example.com"

    def test_dev_code_means_nothing_when_off(self, google, client):
        google.token_status = 400
        body = {"code": "dev", "verifier": "v", "redirect_uri": CALLBACK}
        assert client.post("/auth/google/finish", json=body).status_code == 400

    @pytest.mark.parametrize("environment", ["prod", "production", "staging"])
    def test_refused_in_production(self, environment):
        with pytest.raises(ValidationError, match="DEV_LOGIN"):
            Settings(environment=environment, dev_login=True)
