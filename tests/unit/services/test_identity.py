# /tests/unit/services/test_identity.py
"""Turning a token into claims — and nothing else. No permission decision lives here.

The Firebase tests do not exercise RS256 or `exp`: that is firebase-admin's job and
is tested upstream. What is tested here is the contract this project owns — which
SDK failure becomes which of our exceptions, and how a claims dict becomes a
VerifiedIdentity. Getting that mapping wrong is what logs every user out once an hour.
"""

import pytest
from firebase_admin import auth as firebase_auth

from config import AuthSettings, Settings
from services.identity import (
    DevIdentityVerifier,
    ExpiredTokenError,
    FirebaseIdentityVerifier,
    InvalidTokenError,
    build_identity_verifier,
    identity_from_claims,
)

# ── the dev verifier ──────────────────────────────────────────────────────────


async def test_dev_verifier_accepts_a_dev_token() -> None:
    identity = await DevIdentityVerifier("test").verify("dev:Someone@Example.com")
    assert identity.email == "someone@example.com"
    assert identity.provider_uid == "dev:someone@example.com"
    assert identity.providers == ["dev"]


async def test_dev_verifier_rejects_anything_else() -> None:
    verifier = DevIdentityVerifier("test")
    for token in ["", "someone@example.com", "Bearer x", "dev:not-an-email"]:
        with pytest.raises(InvalidTokenError):
            await verifier.verify(token)


async def test_dev_verifier_can_simulate_expiry() -> None:
    """Without this the 401 AUTH_TOKEN_EXPIRED path — the one the client must
    respond to by refreshing rather than signing out — would be untestable offline."""
    with pytest.raises(ExpiredTokenError):
        await DevIdentityVerifier("test").verify("dev-expired:someone@example.com")


def test_dev_verifier_refuses_to_exist_in_production() -> None:
    with pytest.raises(RuntimeError, match="production"):
        DevIdentityVerifier("prod")


# ── claims mapping ────────────────────────────────────────────────────────────


def test_claims_become_an_identity() -> None:
    identity = identity_from_claims(
        {
            "sub": "firebase-uid-1",
            "email": "Someone@Example.com",
            "name": "Some One",
            "picture": "https://example.com/a.png",
            "firebase": {
                "sign_in_provider": "google.com",
                "identities": {"google.com": ["1"], "email": ["someone@example.com"]},
            },
        }
    )
    assert identity.provider_uid == "firebase-uid-1"
    assert identity.email == "someone@example.com"
    assert identity.display_name == "Some One"
    assert identity.photo_url == "https://example.com/a.png"
    # "email" and "phone" are Firebase's own bookkeeping keys, not sign-in providers.
    assert identity.providers == ["google.com"]


def test_claims_fall_back_to_the_sign_in_provider() -> None:
    identity = identity_from_claims(
        {"sub": "u", "email": "a@b.com", "firebase": {"sign_in_provider": "github.com"}}
    )
    assert identity.providers == ["github.com"]


def test_claims_without_a_subject_are_invalid() -> None:
    with pytest.raises(InvalidTokenError, match="subject"):
        identity_from_claims({"email": "a@b.com"})


def test_claims_without_an_email_are_invalid() -> None:
    """users.email is UNIQUE NOT NULL and is how bootstrap_admin_emails promotes the
    first administrator. A token without one cannot be provisioned."""
    with pytest.raises(InvalidTokenError, match="email"):
        identity_from_claims({"sub": "u"})


# ── firebase error mapping ────────────────────────────────────────────────────


@pytest.fixture
def firebase_verifier(monkeypatch: pytest.MonkeyPatch) -> FirebaseIdentityVerifier:
    """Construct without initializing a real Firebase app — no credentials, no I/O."""
    monkeypatch.setattr(
        FirebaseIdentityVerifier, "_build_app", lambda self, settings: object()
    )
    return FirebaseIdentityVerifier(AuthSettings(firebase_project_id="test-project"))


async def test_an_expired_token_is_not_an_invalid_one(
    firebase_verifier: FirebaseIdentityVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both are 401, but one means refresh-and-continue and the other means you are
    signed out. Collapsing them produces an app that logs users out every hour."""

    def _raise(*args: object, **kwargs: object) -> None:
        raise firebase_auth.ExpiredIdTokenError("expired", cause=None)

    monkeypatch.setattr(firebase_auth, "verify_id_token", _raise)
    with pytest.raises(ExpiredTokenError):
        await firebase_verifier.verify("token")


@pytest.mark.parametrize(
    "exception",
    [
        firebase_auth.InvalidIdTokenError("bad signature"),
        firebase_auth.CertificateFetchError("unreachable", cause=None),
        ValueError("malformed"),
    ],
)
async def test_every_other_failure_is_an_invalid_token(
    firebase_verifier: FirebaseIdentityVerifier,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
) -> None:
    def _raise(*args: object, **kwargs: object) -> None:
        raise exception

    monkeypatch.setattr(firebase_auth, "verify_id_token", _raise)
    with pytest.raises(InvalidTokenError):
        await firebase_verifier.verify("token")


async def test_a_valid_token_yields_an_identity(
    firebase_verifier: FirebaseIdentityVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        firebase_auth,
        "verify_id_token",
        lambda *args, **kwargs: {"sub": "u1", "email": "a@b.com"},
    )
    identity = await firebase_verifier.verify("token")
    assert identity.provider_uid == "u1"


# ── selection ─────────────────────────────────────────────────────────────────


def test_disabled_auth_builds_no_verifier() -> None:
    settings = Settings(_env_file=None, environment="dev", auth=AuthSettings(enabled=False))
    assert build_identity_verifier(settings) is None


def test_the_dev_provider_selects_the_dev_verifier() -> None:
    settings = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))
    assert isinstance(build_identity_verifier(settings), DevIdentityVerifier)
