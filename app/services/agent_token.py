import base64
import binascii
import hashlib
import hmac
import json
import re
import time

from app.settings import Settings

MAX_CLOCK_SKEW_SECONDS = 60


def _decode_segment(segment: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise ValueError("Invalid base64url segment")
    return base64.b64decode(
        segment + "=" * (-len(segment) % 4), altchars=b"-_", validate=True
    )


def verify_agent_token(
    token: str, settings: Settings, expected_audience: str
) -> dict[str, object] | None:
    """Verify a short-lived WordPress HS256 token before trusting its claims."""
    claims, _ = verify_agent_token_with_reason(token, settings, expected_audience)
    return claims


def verify_agent_token_with_reason(
    token: str, settings: Settings, expected_audience: str
) -> tuple[dict[str, object] | None, str | None]:
    """Verify a token and return a safe, non-secret reason when it is rejected."""
    if not settings.agent_shared_secret or not isinstance(token, str):
        return None, "secret_not_configured" if not settings.agent_shared_secret else "token_missing"

    try:
        header_segment, payload_segment, signature_segment = token.split(".")
        header = json.loads(_decode_segment(header_segment))
        if not isinstance(header, dict) or header.get("alg") != "HS256":
            return None, "invalid_header"

        signature = _decode_segment(signature_segment)
        expected_signature = hmac.new(
            settings.agent_shared_secret.encode("utf-8"),
            f"{header_segment}.{payload_segment}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected_signature):
            return None, "signature_mismatch"

        claims = json.loads(_decode_segment(payload_segment))
        if not isinstance(claims, dict) or "sub" not in claims:
            return None, "invalid_claims"
        if claims.get("aud") != expected_audience:
            return None, "audience_mismatch"
        if claims.get("scope") != "assistant:chat:stream":
            return None, "scope_mismatch"

        issued_at = claims.get("iat")
        expires_at = claims.get("exp")
        # bool is a subclass of int, but is not a valid token timestamp.
        if type(issued_at) is not int or type(expires_at) is not int:
            return None, "invalid_timestamps"
        now = int(time.time())
        if issued_at > now + MAX_CLOCK_SKEW_SECONDS:
            return None, "issued_in_future"
        if now >= expires_at:
            return None, "expired"
        if expires_at - issued_at > 300:
            return None, "lifetime_too_long"
        return claims, None
    except (ValueError, TypeError, UnicodeError, binascii.Error, RecursionError):
        return None, "malformed_token"
