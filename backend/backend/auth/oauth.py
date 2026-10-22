import secrets
from datetime import UTC, datetime, timedelta

import httpx
import jwt
from fastapi import HTTPException

from backend.config import get_settings
from backend.credentials import credentials
from backend.database import execute_query, execute_write

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

JWT_ALGORITHM = "HS256"

# Every claim a self-issued token must carry. PyJWT only validates a claim
# it finds, so a token minted without ``exp`` would otherwise verify
# forever; ``require`` turns each absent claim into a hard failure.
REQUIRED_CLAIMS = ["exp", "iss", "aud", "sub", "type"]


class InvalidTokenTypeError(jwt.InvalidTokenError):
    """A token of the wrong ``type`` for the call site that decoded it.

    An ``InvalidTokenError`` subclass so a caller that does not care about
    the distinction still catches it with everything else; the two call
    sites that answer with their own message catch this one first.
    """


def decode_token(raw: str, *, expected_type: str, verify_exp: bool = True) -> dict:
    """Verify a self-issued JWT and return its claims.

    The single seam every verifying decode goes through: the access cookie
    in ``auth/guards.py``, the refresh endpoint and logout in
    ``routers/auth.py``. Algorithm, required claims, audience, issuer and
    the ``type`` claim are pinned here once rather than re-specified at each
    call site. A rejected token raises a ``jwt.InvalidTokenError`` subclass.

    ``expected_type`` is how a call site says which kind of token belongs
    there — ``"access"`` for the session cookie, ``"refresh"`` for the
    refresh and logout endpoints. Logout shipped as the call site that
    forgot to check, so an access token could revoke a refresh row. It is
    required, with no default: an optional check is one a future call site
    can forget in exactly the way logout did, which defeats the point of
    moving enforcement to this seam.

    ``verify_exp=False`` exists for logout, which revokes an
    expired-but-otherwise-valid refresh token. Signature, issuer, audience,
    claim presence and ``type`` are still enforced in that mode.
    """
    settings = get_settings()
    payload = jwt.decode(
        raw,
        credentials.get("jwt_signing_key"),
        algorithms=[JWT_ALGORITHM],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": REQUIRED_CLAIMS, "verify_exp": verify_exp},
    )
    if payload.get("type") != expected_type:
        raise InvalidTokenTypeError(f"token type is not {expected_type!r}")
    return payload


async def exchange_google_code(code: str, redirect_uri: str) -> dict[str, str]:
    """Exchange Google auth code for user email and name."""
    settings = get_settings()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": settings.google_oauth_client_id,
                "client_secret": credentials.get("google_oauth_client_secret"),
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Failed to exchange Google auth code.")
    try:
        id_token = resp.json()["id_token"]
    except (KeyError, ValueError) as exc:
        # A 200 from the token endpoint carrying no id_token (or no JSON at
        # all) is the same class of problem as the non-200 above: nothing the
        # server did wrong, and nothing a retry fixes. Without this the
        # KeyError escapes the login route as a 500.
        raise HTTPException(
            status_code=400, detail="Google token response carried no id_token."
        ) from exc
    # The id_token came straight from Google's token endpoint over TLS in
    # the call above, so its signature is trusted via the transport rather
    # than by fetching Google's JWKS. OpenID Connect Core 1.0 §3.1.3.7
    # ("ID Token Validation") permits exactly this: "If the ID Token is
    # received via direct communication between the Client and the Token
    # Endpoint (which it is in this flow), the TLS server validation MAY be
    # used to validate the issuer in place of checking the token signature."
    # The claims it carries are still checked: an id_token minted for another
    # client, or an expired one, must not mint a JACKPOT session.
    try:
        payload = jwt.decode(
            id_token,
            audience=settings.google_oauth_client_id,
            issuer=settings.google_id_token_issuers,
            options={
                "verify_signature": False,
                "verify_exp": True,
                "verify_aud": True,
                "verify_iss": True,
                "require": ["exp", "aud", "iss", "email"],
            },
        )
    except jwt.InvalidTokenError as exc:
        # A bad id_token is a caller-side failure, same class of problem as
        # the non-200 above — not a server fault. Without this it would
        # surface as a 500 from the login route, which awaits this bare.
        raise HTTPException(status_code=400, detail="Failed to verify Google id_token.") from exc
    return {"email": payload["email"], "name": payload.get("name", "")}


def _new_jti() -> str:
    # 16 url-safe random bytes ≈ 22 chars; ample entropy for a JWT ID
    # whose only role is to key a server-side row in refresh_tokens.
    return secrets.token_urlsafe(16)


def issue_access_token(user_id: int, email: str, *, jti: str | None = None) -> str:
    """Mint a stateless access JWT.

    P1: every access token now carries a ``jti`` claim. Access tokens are
    not tracked server-side (still stateless and short-lived), but having a
    JTI makes downstream audit/debug work easier without breaking
    backwards-compatibility (the claim is ignored by older guards).
    """
    settings = get_settings()
    return jwt.encode(
        {
            "sub": str(user_id),
            "email": email,
            "exp": datetime.now(UTC) + timedelta(seconds=settings.access_token_lifetime_seconds),
            "type": "access",
            "jti": jti or _new_jti(),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        credentials.get("jwt_signing_key"),
        algorithm=JWT_ALGORITHM,
    )


def issue_refresh_token(
    user_id: int,
    email: str,
    *,
    jti: str | None = None,
) -> tuple[str, str, datetime, datetime]:
    """Mint a refresh JWT and return ``(token, jti, issued_at, expires_at)``.

    P1: callers need the JTI and the issued/expiry timestamps so they can
    register the token in ``refresh_tokens`` for single-use rotation.
    Returning a tuple keeps the caller honest — there is no path that
    issues a refresh token without obtaining the bookkeeping needed to
    track it.
    """
    settings = get_settings()
    issued_at = datetime.now(UTC)
    expires_at = issued_at + timedelta(seconds=settings.refresh_token_lifetime_seconds)
    token_jti = jti or _new_jti()
    encoded = jwt.encode(
        {
            "sub": str(user_id),
            "email": email,
            "iat": int(issued_at.timestamp()),
            "exp": expires_at,
            "type": "refresh",
            "jti": token_jti,
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        credentials.get("jwt_signing_key"),
        algorithm=JWT_ALGORITHM,
    )
    return encoded, token_jti, issued_at, expires_at


def register_refresh_token(
    *,
    jti: str,
    user_id: int,
    issued_at: datetime,
    expires_at: datetime,
    db_conn,
) -> None:
    """Insert a freshly-minted refresh-token row.

    Wraps ``execute_write`` so callers do not have to duplicate the SQL
    or remember the column order. The caller passes ``db_conn`` so the
    insert participates in the same transaction as the surrounding
    request handler.
    """
    execute_write(
        """
        INSERT INTO refresh_tokens (
            jti, user_id, issued_at, expires_at
        ) VALUES (
            :jti, :user_id, :issued_at, :expires_at
        )
        """,
        {
            "jti": jti,
            "user_id": user_id,
            "issued_at": issued_at,
            "expires_at": expires_at,
        },
        conn=db_conn,
    )


def check_domain_whitelist(email: str) -> bool:
    domain = email.split("@")[-1].lower()
    rows = execute_query(
        "SELECT 1 FROM domain_whitelist WHERE LOWER(domain) = :d LIMIT 1",
        {"d": domain},
    )
    return bool(rows)


def get_user_by_email(email: str) -> dict | None:
    rows = execute_query(
        """
        SELECT id, email, name, organization_id, is_active,
               created_by_id, deleted_by_id, reactivated_by_id,
               created_at, updated_at
          FROM users
         WHERE email = :e AND is_active = TRUE
         LIMIT 1
        """,
        {"e": email},
    )
    return rows[0] if rows else None
