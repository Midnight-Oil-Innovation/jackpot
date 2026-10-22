"""JWT hardening: algorithm pinning, required claims, audience and issuer.

Written red-first for the python-jose -> PyJWT migration. Every test
observes behavior through ``backend.auth.oauth.decode_token`` because that
is the single seam all three verifying decodes route through (the access
cookie in ``auth/guards.py``, the refresh endpoint and logout in
``routers/auth.py``). One guard there covers all of them; a guard repeated
at each call site is three chances to forget one.
"""

import hashlib
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException, Request

from backend.auth.guards import get_current_user
from backend.auth.oauth import (
    JWT_ALGORITHM,
    InvalidTokenTypeError,
    decode_token,
    exchange_google_code,
)
from backend.config import Settings, get_settings
from backend.credentials import CredentialError, CredentialNotFoundError

JWT_KEY = "test-signing-key-not-a-real-secret-32b+"
_OMIT = object()


@pytest.fixture(autouse=True)
def signing_key(fake_credentials):
    fake_credentials.set("jwt_signing_key", JWT_KEY)
    fake_credentials.set("google_oauth_client_secret", "test-oauth-secret")
    return JWT_KEY


def _claims(**overrides) -> dict:
    settings = get_settings()
    claims = {
        "sub": "1",
        "email": "user@example.com",
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "type": "access",
        "jti": "jti-1",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not _OMIT}


def _mint(key=JWT_KEY, algorithm=JWT_ALGORITHM, **overrides) -> str:
    return jwt.encode(_claims(**overrides), key, algorithm=algorithm)


def test_valid_token_accepted():
    payload = decode_token(_mint(), expected_type="access")
    assert payload["sub"] == "1"
    assert payload["type"] == "access"


def test_alg_none_rejected():
    # The unsigned-token attack: a token whose header claims no algorithm.
    forged = jwt.encode(_claims(), key=None, algorithm="none")
    with pytest.raises(jwt.InvalidAlgorithmError):
        decode_token(forged, expected_type="access")


def test_hs_rs_algorithm_confusion_rejected():
    # An RS256-signed token must not be accepted by a verifier that only
    # trusts HS256, whatever the header says.
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(_claims(), private_key, algorithm="RS256")
    with pytest.raises(jwt.InvalidAlgorithmError):
        decode_token(forged, expected_type="access")


def test_token_signed_with_another_key_rejected():
    with pytest.raises(jwt.InvalidSignatureError):
        decode_token(_mint(key="a-different-signing-key-also-32-bytes"), expected_type="access")


def test_expired_rejected():
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(_mint(exp=datetime.now(UTC) - timedelta(seconds=1)), expected_type="access")


def test_expired_accepted_when_exp_verification_is_waived():
    # Logout revokes an expired-but-otherwise-valid refresh token, so the
    # seam has to keep that one escape hatch — and only that one.
    payload = decode_token(
        _mint(exp=datetime.now(UTC) - timedelta(seconds=1)),
        expected_type="access",
        verify_exp=False,
    )
    assert payload["jti"] == "jti-1"


def test_missing_exp_rejected():
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(_mint(exp=_OMIT), expected_type="access")


def test_wrong_audience_rejected():
    with pytest.raises(jwt.InvalidAudienceError):
        decode_token(_mint(aud="some-other-service"), expected_type="access")


def test_missing_audience_rejected():
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(_mint(aud=_OMIT), expected_type="access")


def test_wrong_issuer_rejected():
    with pytest.raises(jwt.InvalidIssuerError):
        decode_token(_mint(iss="https://evil.example.com"), expected_type="access")


def test_missing_issuer_rejected():
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(_mint(iss=_OMIT), expected_type="access")


@pytest.mark.parametrize("claim", ["sub", "type"])
def test_missing_identity_claim_rejected(claim):
    # sub and type are in REQUIRED_CLAIMS for a reason: the route handlers
    # read both off the payload. Dropping either from the require list
    # would push the failure into a KeyError at the call site.
    with pytest.raises(jwt.MissingRequiredClaimError):
        decode_token(_mint(**{claim: _OMIT}), expected_type="access")


def test_personal_api_token_path_unchanged():
    # Personal API tokens are opaque random strings stored as a sha256
    # digest. They never were JWTs and must not become ones by accident.
    from backend.routers import tokens as tokens_module

    raw = "jkpt_a_raw_personal_token_value"
    assert tokens_module._hash_token(raw) == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    assert not hasattr(tokens_module, "jwt")


# --- Google id_token: claims checked even though the signature is not ---

GOOGLE_CLIENT_ID = "1234.apps.googleusercontent.com"


@pytest.fixture
def google_id_token(monkeypatch):
    """Stub Google's token endpoint with an id_token of our choosing."""
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", GOOGLE_CLIENT_ID)
    get_settings.cache_clear()

    def _install(**overrides) -> None:
        claims = {
            "iss": "https://accounts.google.com",
            "aud": GOOGLE_CLIENT_ID,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "email": "person@example.com",
            "name": "A Person",
        }
        claims.update(overrides)
        token = jwt.encode(
            {k: v for k, v in claims.items() if v is not _OMIT},
            "a-key-google-would-use-not-ours-32b",
            algorithm="HS256",
        )

        class _Response:
            status_code = 200

            @staticmethod
            def json() -> dict:
                return {"id_token": token}

        async def _post(self, *args, **kwargs):
            return _Response()

        monkeypatch.setattr(httpx.AsyncClient, "post", _post)

    yield _install
    get_settings.cache_clear()


@pytest.mark.parametrize("issuer", ["https://accounts.google.com", "accounts.google.com"])
async def test_google_id_token_accepted(google_id_token, issuer):
    # Google mints both spellings; both are in google_id_token_issuers and
    # both must pass, or half of real logins break.
    google_id_token(iss=issuer)
    info = await exchange_google_code("auth-code", "https://app.example.com/cb")
    assert info == {"email": "person@example.com", "name": "A Person"}


@pytest.mark.parametrize(
    "overrides",
    [
        # An id_token minted for a different OAuth client must not mint a
        # JACKPOT session, even arriving over a trusted transport.
        pytest.param({"aud": "9999.apps.googleusercontent.com"}, id="another-client"),
        pytest.param({"iss": "https://accounts.evil.example.com"}, id="another-issuer"),
        pytest.param({"exp": datetime.now(UTC) - timedelta(seconds=1)}, id="expired"),
        pytest.param({"email": _OMIT}, id="no-email-claim"),
    ],
)
async def test_bad_google_id_token_is_a_400_not_a_500(google_id_token, overrides):
    # The login route awaits exchange_google_code bare, so a rejected
    # id_token has to leave here as an HTTP error, not a raw jwt exception.
    google_id_token(**overrides)
    with pytest.raises(HTTPException) as caught:
        await exchange_google_code("auth-code", "https://app.example.com/cb")
    assert caught.value.status_code == 400
    assert caught.value.detail == "Failed to verify Google id_token."


async def test_google_token_response_without_an_id_token_is_a_400(monkeypatch):
    # Google answering 200 with no id_token in the body is not something the
    # caller can retry past, and the KeyError must not escape the login route
    # as a 500. Same treatment as the non-200 branch above.
    class _Response:
        status_code = 200

        @staticmethod
        def json() -> dict:
            return {"access_token": "an-access-token-but-no-id-token"}

    async def _post(self, *args, **kwargs):
        return _Response()

    monkeypatch.setattr(httpx.AsyncClient, "post", _post)
    with pytest.raises(HTTPException) as caught:
        await exchange_google_code("auth-code", "https://app.example.com/cb")
    assert caught.value.status_code == 400
    assert caught.value.detail == "Google token response carried no id_token."


def test_credential_failure_is_not_disguised_as_a_bad_token(monkeypatch):
    # guards.py maps CredentialError to a 503 and InvalidTokenError to a
    # 401. decode_token resolves the signing key itself, so it must let a
    # credential-backend failure through unwrapped — swallowing it would
    # turn "auth is down" into "your token is bad".
    def _boom(key: str):
        raise CredentialNotFoundError(f"no {key} here")

    monkeypatch.setattr("backend.auth.oauth.credentials.get", _boom)
    with pytest.raises(CredentialError):
        decode_token("any.token.value", expected_type="access")


# --- type enforced at the seam, not re-specified at each call site ---


def test_expected_type_accepts_a_matching_token():
    payload = decode_token(_mint(type="refresh"), expected_type="refresh")
    assert payload["type"] == "refresh"


def test_expected_type_rejects_a_mismatching_token():
    # A refresh token presented where an access token belongs — the
    # confusion logout was vulnerable to before this guard moved here.
    with pytest.raises(InvalidTokenTypeError):
        decode_token(_mint(type="refresh"), expected_type="access")


def test_invalid_token_type_is_an_invalid_token_error():
    # Call sites that do not care about the distinction catch
    # jwt.InvalidTokenError; the subclass exists only so the ones that
    # want their own message can catch it first.
    assert issubclass(InvalidTokenTypeError, jwt.InvalidTokenError)


def test_omitting_expected_type_is_a_type_error():
    # There is no "do not check the type" mode any more. The parameter used
    # to default to None, which made the seam's whole purpose opt-in: a new
    # call site could forget it the way logout once did, and get neither
    # enforcement nor an error. Forgetting it now fails at the call.
    with pytest.raises(TypeError):
        decode_token(_mint())  # pyright: ignore[reportCallIssue]


# --- the guard's mapping of a credential failure to a 503, end to end ---


@pytest.fixture
def deployed_env(monkeypatch):
    """Leave the local-dev identity bypass so the guard reads the cookie.

    ``get_current_user`` short-circuits to ``mock_user_email`` whenever
    ``env == "local"``, which every other test runs under — so the token
    branch of the guard is unreachable from an HTTP test without this.
    """
    monkeypatch.setenv("ENV", "test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _request_with_access_cookie(token: str) -> Request:
    return Request({"type": "http", "headers": [(b"cookie", f"access={token}".encode())]})


def test_guard_maps_a_credential_failure_to_503_not_401(deployed_env, monkeypatch):
    """ "Auth is down" must not reach the caller as "your token is bad".

    A 401 tells a client to re-authenticate, which it cannot do while the
    signing key is unreachable — and it hides an outage behind what looks
    like ordinary token churn. decode_token resolves the key itself, so
    this mapping lives in the guard and is only observable through it.
    """
    token = _mint()

    def _boom(key: str):
        raise CredentialNotFoundError(f"no {key} here")

    monkeypatch.setattr("backend.auth.oauth.credentials.get", _boom)
    with pytest.raises(HTTPException) as caught:
        get_current_user(_request_with_access_cookie(token))
    assert caught.value.status_code == 503
    assert caught.value.detail == "Authentication temporarily unavailable."


def test_guard_maps_a_bad_token_to_401(deployed_env):
    # The other half of the pair: with the key available, a token signed
    # with the wrong one is a 401. Without this, a guard that answered 503
    # for everything would still pass the test above.
    with pytest.raises(HTTPException) as caught:
        get_current_user(
            _request_with_access_cookie(_mint(key="a-different-signing-key-also-32-bytes"))
        )
    assert caught.value.status_code == 401
    assert caught.value.detail == "Invalid token."


# --- iss and aud must be real values before a deployment boots ---

_DEPLOYED = dict(
    env="gcp",
    google_oauth_client_id="x",
    gcp_project_id="y",
    service_id="org.acme-health.jackpot",
)


def test_deployment_refuses_to_boot_on_the_placeholder_issuer():
    """``iss`` and ``aud`` default to the same string in every deployment.

    decode_token requires and checks both, but a check against a constant
    nobody overrides admits a token minted by any other JACKPOT deployment
    that shares the signing key — which is the one thing requiring them was
    supposed to prevent. Local dev keeps the defaults; anything deployed
    names its own.
    """
    with pytest.raises(RuntimeError, match="jwt_issuer"):
        Settings(
            **_DEPLOYED, jwt_audience="https://jackpot.acme-health.org"
        ).validate_for_production()


def test_deployment_refuses_to_boot_on_the_placeholder_audience():
    with pytest.raises(RuntimeError, match="jwt_audience"):
        Settings(
            **_DEPLOYED, jwt_issuer="https://jackpot.acme-health.org"
        ).validate_for_production()


def test_deployment_with_both_configured_boots():
    Settings(
        **_DEPLOYED,
        jwt_issuer="https://jackpot.acme-health.org",
        jwt_audience="https://jackpot.acme-health.org/api",
    ).validate_for_production()


def test_local_dev_keeps_the_defaults():
    # The defaults are a working local configuration and must stay one —
    # otherwise every contributor's first run fails on config.
    Settings(env="local").validate_for_production()
