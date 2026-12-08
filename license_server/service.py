from __future__ import annotations

from contextlib import contextmanager
import hashlib
import re
import secrets
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .protocol import DEVICE_RE, MAX_LEASE_SECONDS, UUID_RE, sign_lease, verify_lease


class LicenseError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

    def body(self):
        return {"code": self.code, "message": self.message}


SCHEMA = """
CREATE TABLE licenses (
    license_id TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    max_devices INTEGER NOT NULL CHECK(max_devices BETWEEN 1 AND 1000),
    revoked_at INTEGER,
    plan TEXT NOT NULL
);
CREATE TABLE devices (
    license_id TEXT NOT NULL REFERENCES licenses(license_id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    slot_id TEXT NOT NULL UNIQUE,
    activated_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    client_version TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(license_id, device_id)
);
CREATE TABLE audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER NOT NULL,
    event TEXT NOT NULL,
    license_id TEXT NOT NULL,
    device_id TEXT
);
PRAGMA user_version=1;
"""


def code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode("ascii")).hexdigest()


def initialize_database(path: Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")
        elif version != 1:
            raise ValueError("Unsupported licensing database version")
    finally:
        connection.close()


class LicenseService:
    """One SQLite transaction owns validation, seat allocation, and signed issuance."""
    def __init__(self, db_path: Path, private_key: Ed25519PrivateKey, *, lease_seconds=86400,
                 refresh_seconds=14400, clock=time.time):
        self.db_path, self.key, self.clock = Path(db_path), private_key, clock
        if type(lease_seconds) is not int or not 60 <= lease_seconds <= MAX_LEASE_SECONDS:
            raise ValueError("Lease duration must be between 60 seconds and 7 days")
        if type(refresh_seconds) is not int or not 1 <= refresh_seconds < lease_seconds:
            raise ValueError("Refresh interval must be shorter than lease duration")
        self.lease_seconds, self.refresh_seconds = lease_seconds, refresh_seconds
        if not self.db_path.is_file():
            raise ValueError("Licensing database is missing; run init first")
        with self.connection() as connection:
            if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("Unsupported licensing database version")

    @contextmanager
    def connection(self, *, write=False):
        connection = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
            if write:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            if write:
                connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def validate_device(device_id):
        if not isinstance(device_id, str) or not DEVICE_RE.fullmatch(device_id):
            raise LicenseError("INVALID_REQUEST", "device_id must be a lowercase SHA-256 hex digest")
        return device_id

    @staticmethod
    def validate_version(client_version):
        if not isinstance(client_version, str) or len(client_version) > 64 or not re.fullmatch(r"[A-Za-z0-9._+\-]*", client_version):
            raise LicenseError("INVALID_REQUEST", "Invalid client version")
        return client_version

    @staticmethod
    def _audit(connection, now, event, license_id, device_id=None):
        connection.execute("INSERT INTO audit(at,event,license_id,device_id) VALUES(?,?,?,?)",
                           (now, event, license_id, device_id))

    @staticmethod
    def _active(row, now):
        if row is None:
            raise LicenseError("UNKNOWN_LICENSE", "License was not found", 404)
        if row["revoked_at"] is not None:
            raise LicenseError("LICENSE_REVOKED", "License has been revoked", 403)
        if row["expires_at"] <= now:
            raise LicenseError("LICENSE_EXPIRED", "License has expired", 403)

    def _lease(self, row, device_id, slot_id, now, version):
        license_expires = row["expires_at"]
        if type(version) is not int or version not in (1, 2):
            raise ValueError("Unsupported lease version")
        if version == 2:
            refresh = expires = license_expires
        else:
            expires = min(now + self.lease_seconds, license_expires)
            refresh = min(now + self.refresh_seconds, expires)
        payload = {
            "v": version, "license_id": row["license_id"], "device_id": device_id,
            "device_slot_id": slot_id, "issued_at": now,
            "refresh_after": refresh, "expires_at": expires,
            "license_expires_at": license_expires, "plan": row["plan"],
        }
        return {"lease": sign_lease(self.key, payload)}

    def issue(self, *, expires_at: int, max_devices=1, plan="standard", device_id=None) -> dict:
        if device_id is not None:
            device_id = self.validate_device(device_id)
            if max_devices != 1:
                raise ValueError("Offline credentials must be issued for one specific device")
        now = int(self.clock())
        if type(expires_at) is not int or not now < expires_at <= 253402300799:
            raise ValueError("License expiry must be a future UTC timestamp")
        if type(max_devices) is not int or not 1 <= max_devices <= 1000:
            raise ValueError("Device limit must be 1–1000")
        if not isinstance(plan, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", plan):
            raise ValueError("Plan must contain 1–64 letters, digits, '.', '_' or '-'")
        license_id = str(uuid4())
        activation_code = "LS1-" + secrets.token_urlsafe(32)
        result = {"license_id": license_id, "expires_at": expires_at,
                  "max_devices": max_devices, "plan": plan}
        with self.connection(write=True) as connection:
            connection.execute("INSERT INTO licenses(license_id,code_hash,created_at,expires_at,max_devices,plan) VALUES(?,?,?,?,?,?)",
                               (license_id, code_hash(activation_code), now, expires_at, max_devices, plan))
            self._audit(connection, now, "issue", license_id)
            if device_id is None:
                result["activation_code"] = activation_code
            else:
                slot = str(uuid4())
                connection.execute("INSERT INTO devices(license_id,device_id,slot_id,activated_at,last_seen_at) VALUES(?,?,?,?,?)",
                                   (license_id, device_id, slot, now, now))
                result.update(self._lease(result, device_id, slot, now, 2))
                self._audit(connection, now, "issue-offline", license_id, device_id)
        return result

    def activate(self, activation_code, device_id, client_version="", *, lease_version=1) -> dict:
        device_id = self.validate_device(device_id)
        client_version = self.validate_version(client_version)
        if not isinstance(activation_code, str) or not re.fullmatch(r"LS1-[A-Za-z0-9_-]{43}", activation_code.strip()):
            raise LicenseError("INVALID_ACTIVATION_CODE", "Invalid activation code", 401)
        with self.connection(write=True) as connection:
            now = int(self.clock())
            row = connection.execute("SELECT * FROM licenses WHERE code_hash=?", (code_hash(activation_code),)).fetchone()
            if row is None:
                raise LicenseError("INVALID_ACTIVATION_CODE", "Invalid activation code", 401)
            self._active(row, now)
            device = connection.execute("SELECT * FROM devices WHERE license_id=? AND device_id=?",
                                        (row["license_id"], device_id)).fetchone()
            if device:
                slot = device["slot_id"]
                connection.execute("UPDATE devices SET last_seen_at=?,client_version=? WHERE license_id=? AND device_id=?",
                                   (now, client_version, row["license_id"], device_id))
            else:
                count = connection.execute("SELECT COUNT(*) FROM devices WHERE license_id=?", (row["license_id"],)).fetchone()[0]
                if count >= row["max_devices"]:
                    raise LicenseError("DEVICE_LIMIT_REACHED", "License device limit reached", 409)
                slot = str(uuid4())
                connection.execute("INSERT INTO devices(license_id,device_id,slot_id,activated_at,last_seen_at,client_version) VALUES(?,?,?,?,?,?)",
                                   (row["license_id"], device_id, slot, now, now, client_version))
            response = self._lease(row, device_id, slot, now, lease_version)
            self._audit(connection, now, "activate", row["license_id"], device_id)
            return response

    def refresh(self, lease, device_id, client_version="", *, lease_version=1) -> dict:
        device_id = self.validate_device(device_id)
        client_version = self.validate_version(client_version)
        now = int(self.clock())
        try:
            payload = verify_lease(self.key.public_key(), lease, now=now)
        except (ValueError, TypeError, UnicodeError, OverflowError) as exc:
            raise LicenseError("INVALID_LEASE", "Invalid signed lease", 401) from exc
        if payload["device_id"] != device_id:
            raise LicenseError("DEVICE_MISMATCH", "Lease belongs to another device", 403)
        with self.connection(write=True) as connection:
            now = int(self.clock())
            row = connection.execute("SELECT * FROM licenses WHERE license_id=?", (payload["license_id"],)).fetchone()
            self._active(row, now)
            device = connection.execute("SELECT * FROM devices WHERE license_id=? AND device_id=?",
                                        (payload["license_id"], device_id)).fetchone()
            if not device or device["slot_id"] != payload["device_slot_id"]:
                raise LicenseError("DEVICE_RESET", "Device activation has been reset", 403)
            response = self._lease(row, device_id, device["slot_id"], now, lease_version)
            connection.execute("UPDATE devices SET last_seen_at=?,client_version=? WHERE license_id=? AND device_id=?",
                               (now, client_version, row["license_id"], device_id))
            self._audit(connection, now, "refresh", row["license_id"], device_id)
            return response

    def list_licenses(self, license_id=None) -> list[dict]:
        with self.connection() as connection:
            query = "SELECT license_id,created_at,expires_at,max_devices,revoked_at,plan FROM licenses"
            rows = connection.execute(query + (" WHERE license_id=?" if license_id else " ORDER BY created_at,license_id"),
                                      (license_id,) if license_id else ()).fetchall()
            result = []
            now = int(self.clock())
            for row in rows:
                item = dict(row)
                item["status"] = "revoked" if row["revoked_at"] is not None else "expired" if row["expires_at"] <= now else "active"
                item["devices"] = [dict(device) for device in connection.execute(
                    "SELECT device_id,slot_id,activated_at,last_seen_at,client_version FROM devices WHERE license_id=? ORDER BY activated_at,device_id",
                    (row["license_id"],))]
                result.append(item)
            return result

    def revoke(self, license_id: str):
        now = int(self.clock())
        with self.connection(write=True) as connection:
            cursor = connection.execute("UPDATE licenses SET revoked_at=COALESCE(revoked_at,?) WHERE license_id=?", (now, license_id))
            if not cursor.rowcount:
                raise LicenseError("UNKNOWN_LICENSE", "License was not found", 404)
            self._audit(connection, now, "revoke", license_id)

    def reset_device(self, license_id: str, device_id: str | None = None) -> int:
        if device_id is not None:
            self.validate_device(device_id)
        with self.connection(write=True) as connection:
            if not connection.execute("SELECT 1 FROM licenses WHERE license_id=?", (license_id,)).fetchone():
                raise LicenseError("UNKNOWN_LICENSE", "License was not found", 404)
            cursor = connection.execute("DELETE FROM devices WHERE license_id=?" + (" AND device_id=?" if device_id else ""),
                                        (license_id, device_id) if device_id else (license_id,))
            self._audit(connection, int(self.clock()), "reset-device" if device_id else "reset-all-devices", license_id, device_id)
            return cursor.rowcount
