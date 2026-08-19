# /tests/unit/test_config_auth.py
"""The auth configuration group, and the one thing it must refuse to do.

`Settings(_env_file=None)` throughout: these tests assert on defaults and explicit
values, and a developer's src/.env would otherwise decide whether they pass.
"""

import pytest
from pydantic import ValidationError

from config import AuthSettings, Settings


def test_auth_defaults_to_firebase_and_enabled() -> None:
    """Safe by default: auth on, Firebase, no bootstrap admins. A project id is
    supplied here because the defaults alone are deliberately not a bootable
    configuration — see test_firebase_provider_requires_a_project_id."""
    auth = Settings(_env_file=None, auth=AuthSettings(firebase_project_id="p")).auth
    assert auth.enabled is True
    assert auth.provider == "firebase"
    assert auth.bootstrap_admin_emails == []
    assert auth.last_seen_throttle_seconds == 300
    assert auth.admin_audit_enabled is True


def test_bootstrap_admin_emails_accepts_a_comma_separated_string() -> None:
    """A .env file holds strings, not JSON arrays. Both spellings must work."""
    auth = AuthSettings(bootstrap_admin_emails="Boss@Example.com, second@example.com")
    assert auth.bootstrap_admin_emails == ["boss@example.com", "second@example.com"]


def test_bootstrap_admin_emails_are_lowercased() -> None:
    """Comparison against a token's email must not turn on the caller's shift key."""
    auth = AuthSettings(bootstrap_admin_emails=["Boss@Example.COM"])
    assert auth.bootstrap_admin_emails == ["boss@example.com"]


def test_production_refuses_the_dev_verifier() -> None:
    with pytest.raises(ValidationError, match="dev"):
        Settings(
            _env_file=None,
            environment="prod",
            auth=AuthSettings(provider="dev", firebase_project_id="p"),
        )


def test_production_refuses_auth_disabled() -> None:
    with pytest.raises(ValidationError, match="auth"):
        Settings(
            _env_file=None,
            environment="prod",
            auth=AuthSettings(enabled=False, firebase_project_id="p"),
        )


def test_firebase_provider_requires_a_project_id() -> None:
    """aud and iss are both checked against the project id — without it there is
    nothing to verify a token against."""
    with pytest.raises(ValidationError, match="firebase_project_id"):
        Settings(_env_file=None, auth=AuthSettings(provider="firebase"))


def test_dev_provider_needs_no_project_id() -> None:
    settings = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))
    assert settings.auth.firebase_project_id is None
