"""Stripe v1 signature verification and deterministic local fixture signing."""
import hashlib
import hmac
import time
from collections import defaultdict


def sign_payload(raw: bytes, secret: str, *, timestamp: int | None = None) -> str:
    """Sign a local test fixture. The real Stripe endpoint receives headers from Stripe."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    signature = _digest(str(timestamp), raw, secret)
    return f"t={timestamp},v1={signature}"


def _digest(timestamp: str, raw: bytes, secret: str) -> str:
    signed = timestamp.encode("ascii") + b"." + raw
    return hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()


def verify_signature(raw: bytes, header: str, secret: str, *, timestamp: int | None = None) -> bool:
    if not secret or not header:
        return False
    fields: dict[str, list[str]] = defaultdict(list)
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key in {"t", "v1"}:
            fields[key].append(value)
    if len(fields["t"]) != 1:
        return False
    stamp = fields["t"][0]
    if not (1 <= len(stamp) <= 12 and stamp.isascii() and stamp.isdigit()):
        return False
    clock = time.time() if timestamp is None else timestamp
    if abs(clock - int(stamp)) > 300:
        return False
    expected = _digest(stamp, raw, secret)
    return any(s.isascii() and hmac.compare_digest(s, expected) for s in fields["v1"])
