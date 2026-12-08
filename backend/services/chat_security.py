import hashlib
import hmac
import secrets


def issue_token() -> tuple[str, str]:
    """Return raw token (show once) and SHA-256 hash (store only this)."""
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_token(presented: str, stored_hash: str) -> bool:
    if not presented or len(presented) > 256:
        return False
    digest = hashlib.sha256(presented.encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, stored_hash)
