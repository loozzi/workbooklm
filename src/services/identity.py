# /src/services/identity.py

import asyncio
from typing import Protocol, runtime_checkable

import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials
from pydantic import BaseModel, Field

from config import AuthSettings, Settings

_NON_PROVIDER_IDENTITY_KEYS = frozenset({"email", "phone"})

_DEV_PREFIX = "dev:"
_DEV_EXPIRED_PREFIX = "dev-expired:"

_FIREBASE_APP_NAME = "workbooklm"


class IdentityError(Exception):
    """A token could not be turned into an identity."""


class InvalidTokenError(IdentityError):
    """Bad signature, wrong audience, wrong issuer, or unusable claims. Sign out."""


class ExpiredTokenError(IdentityError):
    """Well-formed and correctly signed, but past its `exp`. Refresh and retry."""


class VerifiedIdentity(BaseModel):
    """Who the caller is, according to the identity provider; says nothing about access."""

    provider_uid: str
    email: str
    display_name: str | None = None
    photo_url: str | None = None
    providers: list[str] = Field(default_factory=list)


@runtime_checkable
class IdentityVerifier(Protocol):
    async def verify(self, token: str) -> VerifiedIdentity: ...


def identity_from_claims(claims: dict) -> VerifiedIdentity:
    """Map a verified claims dict onto our own shape."""
    provider_uid = claims.get("sub") or claims.get("uid")
    if not provider_uid:
        raise InvalidTokenError("token carries no subject")

    email = claims.get("email")
    if not email:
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
    """Validates a real Firebase ID token."""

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
            raise InvalidTokenError(str(exc)) from exc
        return identity_from_claims(claims)


class DevIdentityVerifier:
    """Accepts `dev:<email>` and synthesizes an identity."""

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
    """The verifier the app should use, or None when auth is switched off entirely."""
    if not settings.auth.enabled:
        return None
    if settings.auth.provider == "dev":
        return DevIdentityVerifier(settings.environment)
    return FirebaseIdentityVerifier(settings.auth)
