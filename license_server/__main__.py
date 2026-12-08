"""Administrator CLI. Its management commands are never exposed over HTTP."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .http import create_server
from .protocol import load_private_key, public_key_string, write_private_key
from .service import LicenseError, LicenseService, initialize_database


def arguments():
    parser = argparse.ArgumentParser(description="Lushi license administrator and API server")
    parser.add_argument("--data-dir", required=True, type=Path, help="Server-only database/key directory; never distribute it")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create database and signing key; never overwrite an existing key")
    issue = commands.add_parser("issue", help="Issue a code; its plaintext is displayed only once")
    issue.add_argument("--max-devices", type=int, default=1)
    offline = commands.add_parser("issue-offline", help="Sign an authorization file for one device without running the API")
    offline.add_argument("--device-id", required=True)
    offline.add_argument("--output", type=Path, help="A .lushi-license path inside the issuer's data directory")
    for command in (issue, offline):
        duration = command.add_mutually_exclusive_group(required=True)
        duration.add_argument("--days", type=int)
        duration.add_argument("--expires-at", help="ISO 8601 timestamp with Z or an explicit UTC offset")
        command.add_argument("--plan", default="standard")
    listing = commands.add_parser("list", help="List licenses and allocated devices without codes/hashes")
    listing.add_argument("--license-id")
    revoke = commands.add_parser("revoke", help="Permanently revoke a license")
    revoke.add_argument("license_id")
    reset = commands.add_parser("reset-device", help="Release seats; previous signed leases cannot renew")
    reset.add_argument("license_id")
    devices = reset.add_mutually_exclusive_group(required=True)
    devices.add_argument("--device-id")
    devices.add_argument("--all", action="store_true")
    serve = commands.add_parser("serve", help="Run activation/refresh API only")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--lease-seconds", type=int, default=86400, help="Lifetime of legacy v1 leases")
    serve.add_argument("--refresh-seconds", type=int, default=14400, help="Refresh interval of legacy v1 leases")
    serve.add_argument("--requests-per-minute", type=int, default=60)
    serve.add_argument("--tls-cert", type=Path)
    serve.add_argument("--tls-key", type=Path)
    return parser


def utc_expiry(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Expiry timestamp must include Z or a UTC offset")
    return int(parsed.astimezone(timezone.utc).timestamp())


def issue_offline_file(service: LicenseService, data: Path, args, expiry: int) -> dict:
    output = args.output or Path("issued") / f"license-{uuid4().hex}.lushi-license"
    output = (data / output).resolve()
    if not output.is_relative_to(data) or output.suffix.lower() != ".lushi-license":
        raise ValueError("Offline authorization files must use .lushi-license inside the issuer's data directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    issued = None
    stream = output.open("x", encoding="utf-8")
    try:
        with stream:
            issued = service.issue(expires_at=expiry, plan=args.plan, device_id=args.device_id)
            json.dump(issued.pop("lease"), stream, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            output.unlink(missing_ok=True)
        finally:
            if issued is not None:
                service.revoke(issued["license_id"])
        raise
    return {**issued, "license_file": str(output)}


def main(argv=None):
    args = arguments().parse_args(argv)
    data = args.data_dir.expanduser().resolve()
    db, key_path, public_path = data / "licenses.sqlite3", data / "private_key.pem", data / "public-key.json"
    try:
        if args.command == "init":
            if db.exists() or key_path.exists() or public_path.exists():
                raise ValueError("Data directory already contains licensing files; init will not replace them")
            data.mkdir(parents=True, exist_ok=True, mode=0o700)
            key = Ed25519PrivateKey.generate()
            write_private_key(key_path, key)
            initialize_database(db)
            with public_path.open("x", encoding="utf-8") as stream:
                json.dump({"v": 1, "algorithm": "Ed25519", "public_key": public_key_string(key)}, stream, indent=2)
            result = {"initialized": True, "database": str(db), "public_key_file": str(public_path)}
        else:
            key = load_private_key(key_path)
            service = LicenseService(db, key, lease_seconds=getattr(args, "lease_seconds", 86400),
                                     refresh_seconds=getattr(args, "refresh_seconds", 14400))
            if args.command in ("issue", "issue-offline"):
                if args.days is not None:
                    if not 1 <= args.days <= 36500:
                        raise ValueError("Days must be between 1 and 36500")
                    expiry = int(time.time()) + args.days * 86400
                else:
                    expiry = utc_expiry(args.expires_at)
                if args.command == "issue-offline":
                    result = issue_offline_file(service, data, args, expiry)
                else:
                    result = service.issue(expires_at=expiry, max_devices=args.max_devices, plan=args.plan)
            elif args.command == "list":
                result = {"licenses": service.list_licenses(args.license_id)}
            elif args.command == "revoke":
                service.revoke(args.license_id)
                result = {"revoked": True, "license_id": args.license_id}
            elif args.command == "reset-device":
                count = service.reset_device(args.license_id, args.device_id)
                result = {"released_devices": count, "license_id": args.license_id}
            else:
                server = create_server(service, host=args.host, port=args.port, certfile=args.tls_cert,
                                       keyfile=args.tls_key, requests_per_minute=args.requests_per_minute)
                scheme = "https" if args.tls_cert else "http"
                print(f"Licensing API listening on {scheme}://{args.host}:{server.server_port}; administrator API disabled", flush=True)
                try:
                    server.serve_forever(poll_interval=.25)
                except KeyboardInterrupt:
                    pass
                finally:
                    server.server_close()
                return 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error, LicenseError) as error:
        # All exceptions here use fixed diagnostics; no activation code or key is echoed.
        code = error.code if isinstance(error, LicenseError) else "ADMIN_ERROR"
        print(json.dumps({"code": code, "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
