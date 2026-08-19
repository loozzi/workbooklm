# /src/services/identity.py

import asyncio
from typing import Protocol, runtime_checkable

import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials
from pydantic import BaseModel, Field

from config import AuthSettings, Settings

# Firebase's identities map carries these alongside the real sign-in providers.
# They are bookkeeping, not providers, and `auth_providers` is meant to answer
# "which button did they click".
_NON_PROVIDER_IDENTITY_KEYS = frozenset({"email", "phone"})

_DEV_PREFIX = "dev:"
_DEV_EXPIRED_PREFIX = "dev-expired:"

# A named app so that constructing a second verifier — in a test, or in a worker
# that also boots the API package — reuses the first rather than raising.
_FIREBASE_APP_NAME = "workbooklm"


class IdentityError(Exception):
    """A token could not be turned into an identity."""


class InvalidTokenError(IdentityError):
    """Bad signature, wrong audience, wrong issuer, or unusable claims. Sign out."""


class ExpiredTokenError(IdentityError):
    """Well-formed and correctly signed, but past its `exp`. Refresh and retry.

    A sibling of InvalidTokenError, not a subclass, on purpose: the two map to
    different error codes and `except InvalidTokenError` must not swallow this one.
    """


class VerifiedIdentity(BaseModel):
    """Who the caller is, according to the identity provider. Says nothing about
    what they may do — that decision is made in api/auth.py against the database."""

    provider_uid: str
    email: str
    display_name: str | None = None
    photo_url: str | None = None
    providers: list[str] = Field(default_factory=list)


@runtime_checkable
class IdentityVerifier(Protocol):
    async def verify(self, token: str) -> VerifiedIdentity: ...


def identity_from_claims(claims: dict) -> VerifiedIdentity:
    """Map a verified claims dict onto our own shape.

    Separate from the verifier so it can be tested directly: this is the part of
    Firebase integration that is ours to get wrong.
    """
    provider_uid = claims.get("sub") or claims.get("uid")
    if not provider_uid:
        raise InvalidTokenError("token carries no subject")

    email = claims.get("email")
    if not email:
        # users.email is UNIQUE NOT NULL and is what bootstrap_admin_emails matches
        # against. A token without one cannot be provisioned.
        raise InvalidTokenError("token carries no email claim")

    firebase_claims = claims.get("firebase") or {}
    identities = firebase_claims.get("identities") or {}
    providers = sorted(key for key in identities if key not in _NON_PROVIDER_IDENTITY_KEYS)
    if not providers and firebase_claims.get("sign_in_provider"):
        providers = [firebase_claims["sign_in_provider"]]

    return VerifiedIdentity(
        provider_uid=str(provider_uid),
        email=str(email).lower(),
        display_name=claims.get("name"),
        photo_url=claims.get("picture"),
        providers=providers,
    )


class FirebaseIdentityVerifier:
    """Validates a real Firebase ID token.

    Verification makes no network call in the steady state: the SDK caches Google's
    public certificates in-process and refreshes them per their Cache-Control
    max-age. `check_revoked` is deliberately left off — it costs an Identity Toolkit
    round trip per request to buy a revocation guarantee that `users.is_active`
    already provides locally, immediately, and for free.

    The SDK is synchronous, so verification runs in a thread. It is a CPU-bound
    signature check over cached keys, not a blocking network call.
    """

    def __init__(self, settings: AuthSettings) -> None:
        if not settings.firebase_project_id:
            raise ValueError("FirebaseIdentityVerifier requires auth.firebase_project_id")
        self._app = self._build_app(settings)

    def _build_app(self, settings: AuthSettings) -> firebase_admin.App:
        """Its own method so tests can construct the verifier without credentials."""
        try:
            return firebase_admin.get_app(_FIREBASE_APP_NAME)
        except ValueError:
            pass
        # A blank credentials path falls back to Google's default credential chain,
        # which is the normal deployment path. Verification needs only the public
        # certificates either way; the credential is what would let this process act
        # on the project, which it never does.
        credential = (
            credentials.Certificate(settings.firebase_credentials_path)
            if settings.firebase_credentials_path
            else credentials.ApplicationDefault()
        )
        return firebase_admin.initialize_app(
            credential,
            {"projectId": settings.firebase_project_id},
            name=_FIREBASE_APP_NAME,
        )

    async def verify(self, token: str) -> VerifiedIdentity:
        try:
            claims = await asyncio.to_thread(
                firebase_auth.verify_id_token, token, app=self._app, check_revoked=False
            )
        except firebase_auth.ExpiredIdTokenError as exc:
            raise ExpiredTokenError(str(exc)) from exc
        except (firebase_auth.InvalidIdTokenError, firebase_auth.CertificateFetchError) as exc:
            raise InvalidTokenError(str(exc)) from exc
        except ValueError as exc:
            # The SDK raises a bare ValueError for a token that is not even a JWT.
            raise InvalidTokenError(str(exc)) from exc
        return identity_from_claims(claims)


class DevIdentityVerifier:
    """Accepts `dev:<email>` and synthesizes an identity.

    Not a convenience — it is what keeps the test suite and the CLI scripts free of
    a network dependency and of a Firebase project. `dev-expired:<email>` raises
    ExpiredTokenError so the refresh-and-retry path can be tested offline too.
    """

    def __init__(self, environment: str) -> None:
        if environment == "prod":
            raise RuntimeError(
                "DevIdentityVerifier accepts any email as proof of identity and "
                "cannot run in production"
            )

    async def verify(self, token: str) -> VerifiedIdentity:
        if token.startswith(_DEV_EXPIRED_PREFIX):
            raise ExpiredTokenError("simulated expiry")
        if not token.startswith(_DEV_PREFIX):
            raise InvalidTokenError(f"dev tokens look like {_DEV_PREFIX}<email>")

        email = token[len(_DEV_PREFIX) :].strip().lower()
        local, _, domain = email.partition("@")
        if not local or not domain:
            raise InvalidTokenError(f"{email!r} is not an email address")

        return VerifiedIdentity(
            provider_uid=f"{_DEV_PREFIX}{email}",
            email=email,
            display_name=local.replace(".", " ").replace("_", " ").title(),
            photo_url=None,
            providers=["dev"],
        )


def build_identity_verifier(settings: Settings) -> IdentityVerifier | None:
    """The verifier the app should use, or None when auth is switched off entirely.

    None rather than a permissive verifier: with auth disabled there is no token to
    verify, and a verifier that returns an identity for any input is exactly the
    thing that must not exist by accident.
    """
    if not settings.auth.enabled:
        return None
    if settings.auth.provider == "dev":
        return DevIdentityVerifier(settings.environment)
    return FirebaseIdentityVerifier(settings.auth)
