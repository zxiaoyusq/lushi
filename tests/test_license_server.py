from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
from pathlib import Path
import sqlite3
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from license_server.__main__ import main, utc_expiry
from license_server.http import RateLimiter, create_server
from license_server.protocol import b64decode, b64encode, canonical_json, load_private_key, public_key_string, sign_lease, verify_lease, write_private_key
from license_server.service import LicenseError, LicenseService, initialize_database


def device(number=1):
    return hashlib.sha256(f"test-device-{number}".encode()).hexdigest()


@pytest.fixture
def setup(tmp_path):
    now = [1800000000]
    path = tmp_path / "licenses.sqlite3"
    key = Ed25519PrivateKey.generate()
    initialize_database(path)
    service = LicenseService(path, key, clock=lambda: now[0])
    license = service.issue(expires_at=now[0]+30*86400)
    return service, key, license, now


def test_activation_signature_expiry_binding_and_only_hash_persisted(setup):
    service, key, license, now = setup
    response = service.activate(license["activation_code"], device(), "0.1.0")
    payload = verify_lease(key.public_key(), response["lease"], now=now[0])
    assert payload["device_id"] == device() and payload["license_id"] == license["license_id"]
    assert payload["issued_at"] == now[0]
    assert payload["expires_at"] == now[0]+86400
    assert payload["refresh_after"] == now[0]+14400
    with service.connection() as connection:
        row = connection.execute("SELECT * FROM licenses").fetchone()
        assert row["code_hash"] == hashlib.sha256(license["activation_code"].encode()).hexdigest()
    assert "activation_code" not in json.dumps(service.list_licenses())
    for path in service.db_path.parent.glob("licenses.sqlite3*"):
        assert license["activation_code"].encode() not in path.read_bytes()


def test_reactivation_same_device_is_idempotent(setup):
    service, key, license, now = setup
    first = service.activate(license["activation_code"], device())
    now[0] += 5
    second = service.activate(license["activation_code"], device())
    a, b = [verify_lease(key.public_key(), item["lease"]) for item in (first, second)]
    assert a["device_slot_id"] == b["device_slot_id"]
    assert len(service.list_licenses()[0]["devices"]) == 1
    assert b["issued_at"] == now[0]


def test_device_capacity_is_atomic_under_concurrent_activation(setup):
    service, _, _, now = setup
    license = service.issue(expires_at=now[0]+86400, max_devices=3)

    def attempt(number):
        try:
            service.activate(license["activation_code"], device(number))
            return "OK"
        except LicenseError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(attempt, range(24)))
    assert results.count("OK") == 3
    assert results.count("DEVICE_LIMIT_REACHED") == 21
    assert len(service.list_licenses(license["license_id"])[0]["devices"]) == 3


def test_concurrent_same_device_allocates_one_slot(setup):
    service, key, license, _ = setup
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(lambda _: service.activate(license["activation_code"], device()), range(12)))
    slots = {verify_lease(key.public_key(), reply["lease"])["device_slot_id"] for reply in replies}
    assert len(slots) == 1
    assert len(service.list_licenses()[0]["devices"]) == 1


def test_signed_payload_or_signature_tampering_is_rejected(setup):
    service, key, license, _ = setup
    lease = service.activate(license["activation_code"], device())["lease"]
    payload = verify_lease(key.public_key(), lease)
    payload["device_id"] = device(2)
    corrupt_payload = {**lease, "payload": b64encode(canonical_json(payload))}
    corrupt_signature = {**lease, "signature": b64encode(bytes(64))}
    for changed in (corrupt_payload, corrupt_signature):
        with pytest.raises(LicenseError) as error:
            service.refresh(changed, device())
        assert error.value.code == "INVALID_LEASE"


def test_wrong_public_key_does_not_verify(setup):
    service, _, license, _ = setup
    lease = service.activate(license["activation_code"], device())["lease"]
    with pytest.raises(ValueError):
        verify_lease(Ed25519PrivateKey.generate().public_key(), lease)


def test_wrong_device_cannot_refresh(setup):
    service, _, license, _ = setup
    lease = service.activate(license["activation_code"], device())["lease"]
    with pytest.raises(LicenseError) as error:
        service.refresh(lease, device(2))
    assert error.value.code == "DEVICE_MISMATCH"


def test_expired_short_lease_can_refresh_while_license_is_active(setup):
    service, key, license, now = setup
    lease = service.activate(license["activation_code"], device())["lease"]
    now[0] += 86401
    renewed = service.refresh(lease, device())["lease"]
    assert verify_lease(key.public_key(), renewed)["issued_at"] == now[0]


def test_license_expiry_clamps_lease_and_denies_activation_and_refresh(setup):
    service, key, _, now = setup
    license = service.issue(expires_at=now[0]+30)
    lease = service.activate(license["activation_code"], device())["lease"]
    payload = verify_lease(key.public_key(), lease)
    assert payload["expires_at"] == payload["refresh_after"] == license["expires_at"]
    now[0] += 30
    for operation in (lambda: service.refresh(lease, device()), lambda: service.activate(license["activation_code"], device())):
        with pytest.raises(LicenseError) as error:
            operation()
        assert error.value.code == "LICENSE_EXPIRED"


def test_revocation_blocks_activation_and_renewal_persistently(setup):
    service, key, license, now = setup
    lease = service.activate(license["activation_code"], device())["lease"]
    service.revoke(license["license_id"])
    reopened = LicenseService(service.db_path, key, clock=lambda: now[0])
    for operation in (lambda: reopened.refresh(lease, device()), lambda: reopened.activate(license["activation_code"], device())):
        with pytest.raises(LicenseError) as error:
            operation()
        assert error.value.code == "LICENSE_REVOKED"
    # Previously signed leases remain cryptographically valid until their local expiry.
    assert verify_lease(key.public_key(), lease)["expires_at"] > now[0]


def test_reset_releases_seat_and_old_generation_cannot_refresh(setup):
    service, key, license, _ = setup
    old = service.activate(license["activation_code"], device())["lease"]
    assert service.reset_device(license["license_id"], device()) == 1
    new = service.activate(license["activation_code"], device())["lease"]
    assert verify_lease(key.public_key(), old)["device_slot_id"] != verify_lease(key.public_key(), new)["device_slot_id"]
    with pytest.raises(LicenseError) as error:
        service.refresh(old, device())
    assert error.value.code == "DEVICE_RESET"
    service.refresh(new, device())


def test_signing_failure_rolls_back_device_allocation(setup, monkeypatch):
    service, _, license, _ = setup
    def fail(*args):
        raise RuntimeError("test signing failure")
    monkeypatch.setattr(service, "_lease", fail)
    with pytest.raises(RuntimeError):
        service.activate(license["activation_code"], device())
    assert service.list_licenses()[0]["devices"] == []


def test_offline_signing_failure_rolls_back_license_and_seat(setup, monkeypatch):
    service, _, _, now = setup
    before = service.list_licenses()

    def fail(*args):
        raise RuntimeError("test signing failure")

    monkeypatch.setattr(service, "_lease", fail)
    with pytest.raises(RuntimeError, match="test signing failure"):
        service.issue(expires_at=now[0] + 3600, device_id=device())
    assert service.list_licenses() == before


def test_expiry_is_checked_after_acquiring_write_lock(setup, monkeypatch):
    service, _, _, now = setup
    license = service.issue(expires_at=now[0]+2)
    original = service.connection
    @contextmanager
    def delayed(*, write=False):
        with original(write=write) as connection:
            if write:
                now[0] += 3
            yield connection
    monkeypatch.setattr(service, "connection", delayed)
    with pytest.raises(LicenseError) as error:
        service.activate(license["activation_code"], device())
    assert error.value.code == "LICENSE_EXPIRED"


@pytest.mark.parametrize("bad_device", ["", "short", "A"*64, "0"*63, None, 123])
def test_invalid_device_id_is_rejected_without_allocating(setup, bad_device):
    service, _, license, _ = setup
    with pytest.raises(LicenseError) as error:
        service.activate(license["activation_code"], bad_device)
    assert error.value.code == "INVALID_REQUEST"
    assert service.list_licenses()[0]["devices"] == []


def test_missing_license_and_unknown_code_errors_do_not_echo_credentials(setup):
    service, _, license, _ = setup
    wrong = license["activation_code"][:-1] + ("A" if license["activation_code"][-1] != "A" else "B")
    with pytest.raises(LicenseError) as error:
        service.activate(wrong, device())
    assert error.value.code == "INVALID_ACTIVATION_CODE" and wrong not in str(error.value)
    with pytest.raises(LicenseError) as error:
        service.revoke("missing")
    assert error.value.code == "UNKNOWN_LICENSE"


def test_key_persistence_and_exclusive_creation(tmp_path):
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "key.pem"
    write_private_key(path, key)
    loaded = load_private_key(path)
    assert public_key_string(loaded) == public_key_string(key)
    assert len(b64decode(public_key_string(key))) == 32
    with pytest.raises(FileExistsError):
        write_private_key(path, Ed25519PrivateKey.generate())


@contextmanager
def api(service, **kwargs):
    server = create_server(service, port=0, **kwargs)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def post(server, path, body, *, headers=None, raw=False, context=None):
    cls = http.client.HTTPSConnection if context else http.client.HTTPConnection
    options = {"context": context} if context else {}
    client = cls("127.0.0.1", server.server_port, timeout=5, **options)
    data = body if raw else json.dumps(body).encode()
    try:
        client.request("POST", path, body=data, headers={"Content-Type": "application/json", **(headers or {})})
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


def test_http_activation_refresh_and_no_public_admin(setup):
    service, key, license, _ = setup
    with api(service) as server:
        status, reply = post(server, "/v1/activate", {"activation_code": license["activation_code"], "device_id": device(), "client_version": "0.1.0"})
        assert status == 200
        verify_lease(key.public_key(), reply["lease"])
        status, reply = post(server, "/v1/refresh", {"lease": reply["lease"], "device_id": device()})
        assert status == 200
        for route in ("/admin", "/v1/issue", "/v1/revoke", "/v1/list", "/v1/reset-device"):
            status, reply = post(server, route, {})
            assert status == 404 and reply["code"] == "NOT_FOUND"


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"device_id":"a","device_id":"b"}', b'{"a":NaN}', b'{"a":1}'])
def test_http_invalid_json_and_fields_are_rejected(setup, body):
    service, _, _, _ = setup
    with api(service) as server:
        status, reply = post(server, "/v1/activate", body, raw=True)
        assert status == 400 and reply["code"] == "INVALID_REQUEST"


def test_http_rate_limit_origin_and_body_limit(setup):
    service, _, _, _ = setup
    with api(service, requests_per_minute=2) as server:
        status, reply = post(server, "/v1/activate", {}, headers={"Origin": "https://untrusted.example"})
        assert status == 403 and reply["code"] == "ORIGIN_NOT_ALLOWED"
        status, _ = post(server, "/v1/activate", b"x"*16385, raw=True)
        assert status == 413
        post(server, "/v1/activate", {})
        status, reply = post(server, "/v1/activate", {})
        assert status == 429 and reply["code"] == "RATE_LIMITED"


@pytest.mark.parametrize("case,status,code", [
    ("origin", 403, "ORIGIN_NOT_ALLOWED"),
    ("rate", 429, "RATE_LIMITED"),
    ("oversize", 413, "INVALID_REQUEST"),
    ("path", 404, "NOT_FOUND"),
    ("media", 415, "INVALID_REQUEST"),
])
def test_http_rejection_survives_body_arriving_after_headers(setup, case, status, code):
    import time
    service, _, _, _ = setup
    with api(service, requests_per_minute=1) as server:
        if case == "rate":
            assert server.limiter.allow("127.0.0.1")
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        body = b"x"*16385 if case == "oversize" else b"{}"
        try:
            client.putrequest("POST", "/admin" if case == "path" else "/v1/activate")
            client.putheader("Content-Length", str(len(body)))
            client.putheader("Content-Type", "text/plain" if case == "media" else "application/json")
            if case == "origin":
                client.putheader("Origin", "https://untrusted.example")
            client.endheaders()
            # Reproduce separate TCP packets rather than relying on scheduler luck.
            time.sleep(.02)
            client.send(body)
            response = client.getresponse()
            assert response.status == status
            assert json.loads(response.read())["code"] == code
        finally:
            client.close()


def test_oversized_declared_body_is_rejected_after_bounded_read(setup):
    service, _, _, _ = setup
    with api(service) as server:
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        try:
            client.putrequest("POST", "/v1/activate")
            client.putheader("Content-Length", "1000000000")
            client.putheader("Content-Type", "application/json")
            client.endheaders()
            client.send(b"x"*16385)
            # The client deliberately never sends the rest of its declared body.
            response = client.getresponse()
            assert response.status == 413
            assert json.loads(response.read())["code"] == "INVALID_REQUEST"
        finally:
            client.close()


def test_rate_limit_window_expires():
    limiter = RateLimiter(requests=2, seconds=60)
    assert limiter.allow("a", now=0)
    assert limiter.allow("a", now=1)
    assert not limiter.allow("a", now=2)
    assert limiter.allow("a", now=60)


def test_plain_http_cannot_bind_public_interface(setup):
    service, _, _, _ = setup
    with pytest.raises(ValueError, match="loopback"):
        create_server(service, host="0.0.0.0", port=0)


def test_https_transport_with_pinned_test_ca(setup, tmp_path):
    service, _, license, _ = setup
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    import ipaddress
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(tls_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc)-timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc)+timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(tls_key, hashes.SHA256()))
    cert_path, tls_path = tmp_path / "tls-cert.pem", tmp_path / "tls-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    tls_path.write_bytes(tls_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.create_default_context(cafile=str(cert_path))
    with api(service, certfile=cert_path, keyfile=tls_path) as server:
        status, reply = post(server, "/v1/activate", {"activation_code": license["activation_code"], "device_id": device()}, context=context)
        assert status == 200 and "lease" in reply


def test_cli_lifecycle_without_disclosing_codes_in_list(tmp_path, capsys):
    prefix = ["--data-dir", str(tmp_path / "server-private")]
    assert main(prefix+["init"]) == 0
    assert "private_key" not in capsys.readouterr().out
    assert main(prefix+["issue", "--days", "30", "--max-devices", "2"]) == 0
    issued = json.loads(capsys.readouterr().out)
    assert main(prefix+["list"]) == 0
    listing = capsys.readouterr().out
    assert issued["activation_code"] not in listing and "code_hash" not in listing
    assert main(prefix+["revoke", issued["license_id"]]) == 0
    capsys.readouterr()
    assert main(prefix+["reset-device", issued["license_id"], "--all"]) == 0
    capsys.readouterr()
    assert main(prefix+["init"]) == 1
    assert "will not replace" in capsys.readouterr().err


def test_cli_offline_file_activates_only_its_device_without_an_issuer(tmp_path, capsys, monkeypatch):
    from lushi.licensing import LicenseError as ClientLicenseError, LicenseManager

    issuer_dir = tmp_path / "issuer"
    prefix = ["--data-dir", str(issuer_dir)]
    assert main(prefix + ["init"]) == 0
    capsys.readouterr()
    output = Path("issued/test.lushi-license")
    issue = prefix + ["issue-offline", "--device-id", device(), "--days", "30", "--output", output.as_posix()]
    assert main(issue) == 0
    captured = capsys.readouterr()
    issued = json.loads(captured.out)
    path = issuer_dir / output
    raw = path.read_bytes()
    envelope = json.loads(raw)
    assert set(envelope) == {"payload", "signature"}
    assert not {"activation_code", "license", "lease", "payload", "signature"} & set(issued)
    assert envelope["signature"] not in captured.out + captured.err
    private = load_private_key(issuer_dir / "private_key.pem")
    claims = verify_lease(private.public_key(), envelope)
    assert claims["v"] == 2
    assert claims["license_id"] == issued["license_id"]
    assert claims["expires_at"] == issued["expires_at"] == claims["license_expires_at"]
    service = LicenseService(issuer_dir / "licenses.sqlite3", private)
    recorded = service.list_licenses(issued["license_id"])[0]
    assert recorded["max_devices"] == 1
    assert [(row["device_id"], row["slot_id"]) for row in recorded["devices"]] == [
        (device(), claims["device_slot_id"]),
    ]

    public_key = public_key_string(private)
    monkeypatch.setattr("lushi.issuer.PUBLIC_KEY_B64", public_key)
    config = tmp_path / "license-config.json"
    config.write_text(json.dumps({"server_url": "http://127.0.0.1:8769", "public_key": public_key}),
                      encoding="utf-8")

    def forbidden_network(*_):
        pytest.fail("Offline activation made a network request")

    cache = tmp_path / "runtime" / "license.json"
    client = LicenseManager(config, cache, device_id=device(), transport=forbidden_network)
    assert client.import_offline(path) == claims
    restarted = LicenseManager(config, cache, device_id=device(), transport=forbidden_network)
    assert restarted.refresh_if_needed() == claims
    other_cache = tmp_path / "other-runtime" / "license.json"
    other_client = LicenseManager(config, other_cache, device_id=device(2), transport=forbidden_network)
    with pytest.raises(ClientLicenseError) as error:
        other_client.import_offline(path)
    assert error.value.code == "DEVICE_MISMATCH" and not other_cache.exists()

    assert main(issue) == 1
    duplicate = capsys.readouterr()
    assert envelope["signature"] not in duplicate.out + duplicate.err
    assert path.read_bytes() == raw
    assert [row["license_id"] for row in service.list_licenses()] == [issued["license_id"]]


def test_expiry_cli_rejects_ambiguous_timezone():
    with pytest.raises(ValueError):
        utc_expiry("2026-12-01T00:00:00")
    assert utc_expiry("2026-12-01T08:00:00+08:00") == utc_expiry("2026-12-01T00:00:00Z")
