import hmac
from hashlib import sha256


def verify_webhook_signature(secret: str, supplied_signature: str | None, body: bytes) -> bool:
    if not secret or not supplied_signature:
        return False
    supplied = supplied_signature.strip()
    if supplied.startswith("sha256="):
        supplied = supplied.removeprefix("sha256=")
    expected = sha256_hmac(secret.encode(), body)
    return hmac.compare_digest(expected, supplied.lower())


def sha256_hmac(secret: bytes, body: bytes) -> str:
    return hmac.new(secret, body, sha256).hexdigest()
