"""Ed25519 credentials for legacy leases and full-term offline authorization."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

MAX_LEASE_SECONDS = 7 * 24 * 3600
DEVICE_RE = re.compile(r"[0-9a-f]{64}\Z")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
LEASE_FIELDS = {"v", "license_id", "device_id", "device_slot_id", "issued_at", "refresh_after",
                "expires_at", "license_expires_at", "plan"}


def b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def b64decode(value: str, *, maximum=8192) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Invalid base64url")
    try:
        result = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid base64url") from exc
    if b64encode(result) != value:
        raise ValueError("Noncanonical base64url")
    return result


def canonical_json(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def strict_json(raw: bytes):
    def pairs(items):
        output = {}
        for key, value in items:
            if key in output:
                raise ValueError("Duplicate JSON key")
            output[key] = value
        return output

    def reject_constant(value):
        raise ValueError("Non-finite JSON number")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)


def sign_lease(private_key: Ed25519PrivateKey, payload: dict) -> dict:
    raw = canonical_json(payload)
    return {"payload": b64encode(raw), "signature": b64encode(private_key.sign(raw))}


def verify_lease(public_key: Ed25519PublicKey, envelope: dict, *, now: int | None = None) -> dict:
    """Verify authenticity and structure, allowing expired leases for server-side renewal."""
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
        raise ValueError("Invalid lease envelope")
    raw, signature = b64decode(envelope["payload"]), b64decode(envelope["signature"], maximum=100)
    if len(signature) != 64:
        raise ValueError("Invalid signature length")
    try:
        public_key.verify(signature, raw)
    except InvalidSignature as exc:
        raise ValueError("Invalid signature") from exc
    payload = strict_json(raw)
    if not isinstance(payload, dict) or set(payload) != LEASE_FIELDS or canonical_json(payload) != raw:
        raise ValueError("Invalid lease payload")
    version = payload["v"]
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Unsupported lease version")
    for key in ("license_id", "device_slot_id"):
        if not isinstance(payload[key], str) or not UUID_RE.fullmatch(payload[key]):
            raise ValueError("Invalid lease identity")
    if not isinstance(payload["device_id"], str) or not DEVICE_RE.fullmatch(payload["device_id"]):
        raise ValueError("Invalid device identity")
    if not isinstance(payload["plan"], str) or not 1 <= len(payload["plan"]) <= 64:
        raise ValueError("Invalid plan")
    for key in ("issued_at", "refresh_after", "expires_at", "license_expires_at"):
        if type(payload[key]) is not int:
            raise ValueError("Invalid lease time")
    issued, refresh, expires, license_expires = (payload[k] for k in
        ("issued_at", "refresh_after", "expires_at", "license_expires_at"))
    if not 0 <= issued < refresh <= expires <= license_expires <= 253402300799:
        raise ValueError("Invalid lease time ordering")
    if version == 1 and expires - issued > MAX_LEASE_SECONDS:
        raise ValueError("Lease duration exceeds protocol maximum")
    if version == 2 and not refresh == expires == license_expires:
        raise ValueError("Offline authorization must end at the license expiry")
    if now is not None and issued > now + 300:
        raise ValueError("Lease issued in the future")
    return payload


def public_key_string(private_key: Ed25519PrivateKey) -> str:
    return b64encode(private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def write_private_key(path: Path, private_key: Ed25519PrivateKey):
    """Exclusive create; POSIX mode 0600. Windows deployments must restrict directory ACLs."""
    import os
    raw = private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def load_private_key(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("The signing key must be Ed25519")
    return key
