import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from lushi.licensing import LicenseError, LicenseManager, LicenseNetworkError, _post, validate_server_url


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


class Clock:
    def __init__(self):
        self.wall = 1800000000
        self.steady = 100

    def advance(self, seconds):
        self.wall += seconds
        self.steady += seconds


@pytest.fixture
def issuer(tmp_path, monkeypatch):
    clock = Clock()
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr("lushi.issuer.PUBLIC_KEY_B64", b64(public))
    config = tmp_path / "license-config.json"
    config.write_text(json.dumps({"server_url": "http://127.0.0.1:8769", "public_key": b64(public)}))
    cache = tmp_path / "runtime/license.json"
    device = "a" * 64
    calls = []

    def claims(**changes):
        expiry = 1800000000 + 365 * 86400
        value = dict(v=2, license_id="lic-test", device_slot_id="slot-test", device_id=device,
                     issued_at=clock.wall, refresh_after=expiry, expires_at=expiry,
                     license_expires_at=expiry, plan="standard")
        return {**value, **changes}

    def sign(value=None, raw=None):
        raw = raw if raw is not None else json.dumps(value or claims(), sort_keys=True, separators=(",", ":")).encode()
        return {"payload": b64(raw), "signature": b64(private.sign(raw))}

    def transport(url, body, timeout):
        calls.append((url, body, timeout))
        return {"lease": sign()}

    def manager(**kwargs):
        return LicenseManager(config, cache, device_id=kwargs.pop("device_id", device),
                              clock=lambda: clock.wall, monotonic=lambda: clock.steady,
                              transport=kwargs.pop("transport", transport), **kwargs)

    return dict(clock=clock, private=private, public=public, config=config, cache=cache,
                claims=claims, sign=sign, manager=manager, calls=calls, device=device)


def activated(issuer):
    manager = issuer["manager"]()
    manager.activate("LUSHI-TEST-CODE-123")
    return manager


def cached_legacy(issuer):
    manager = issuer["manager"]()
    issued = issuer["clock"].wall
    claims = issuer["claims"](v=1, refresh_after=issued + 100, expires_at=issued + 300)
    manager._persist(issuer["sign"](claims), manager._config())
    return manager


def test_missing_config_and_cache_deny_by_default(tmp_path, issuer):
    manager = LicenseManager(tmp_path / "absent", tmp_path / "cache", device_id="a" * 64)
    with pytest.raises(LicenseError, match="配置") as exc:
        manager.require_valid()
    assert exc.value.code == "NOT_CONFIGURED"
    with pytest.raises(LicenseError) as exc:
        issuer["manager"]().require_valid()
    assert exc.value.code == "NOT_ACTIVATED"


@pytest.mark.parametrize("url", ["http://example.com", "http://localhost.evil.test", "http://192.168.1.2:8080",
                                  "file:///tmp/license", "https://user:pass@example.com", "https://example.com?key=x",
                                  "https://example.com#fragment", "https://example.com:0", "http://[::ffff:c000:201]",
                                  "https://exa mple.com", "http://127.0.0.1\\@example.com"])
def test_insecure_or_ambiguous_servers_rejected(url):
    with pytest.raises(LicenseError):
        validate_server_url(url)


@pytest.mark.parametrize("url", ["https://licenses.example.com", "http://localhost:8000", "http://127.0.0.1:8000",
                                  "http://[::1]:8000", "https://example.com/api/"])
def test_https_and_loopback_supported(url):
    assert validate_server_url(url) == url.rstrip("/")


def test_activation_persists_only_signed_lease_not_activation_code(issuer):
    manager = activated(issuer)
    persisted = issuer["cache"].read_text()
    assert "LUSHI-TEST-CODE-123" not in persisted
    assert "activation_code" not in persisted
    assert manager.require_valid()["device_id"] == issuer["device"]
    assert issuer["manager"]().require_valid()["license_id"] == "lic-test"
    assert issuer["calls"][0][0].endswith("/v2/activate")
    assert manager.status()["lease_version"] == 2
    assert manager.status()["valid"] is True


@pytest.mark.parametrize("variant, error_code", [
    ("wrong-device", "DEVICE_MISMATCH"),
    ("expired", "LICENSE_EXPIRED"),
    ("tampered", "SIGNATURE_INVALID"),
    ("legacy", None),
    ("duplicate-field", None),
])
def test_bad_offline_file_preserves_the_existing_cache(issuer, tmp_path, variant, error_code):
    manager = activated(issuer)
    original = issuer["cache"].read_bytes()
    initial_calls = list(issuer["calls"])
    current_time = issuer["clock"].wall
    claims = issuer["claims"](license_id="another-license")
    if variant == "wrong-device":
        claims["device_id"] = "b" * 64
    elif variant == "expired":
        claims.update(issued_at=current_time - 60, refresh_after=current_time,
                      expires_at=current_time, license_expires_at=current_time)
    elif variant == "legacy":
        claims.update(v=1, refresh_after=current_time + 60, expires_at=current_time + 300)
    envelope = issuer["sign"](claims)
    if variant == "tampered":
        envelope["signature"] = b64(bytes(64))
    contents = json.dumps(envelope)
    if variant == "duplicate-field":
        contents = '{"payload":"duplicate",' + contents[1:]
    path = tmp_path / "bad.lushi-license"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(LicenseError) as exc:
        manager.import_offline(path)
    if error_code is not None:
        assert exc.value.code == error_code
    assert issuer["cache"].read_bytes() == original
    assert issuer["calls"] == initial_calls
    assert manager.require_valid()["license_id"] == "lic-test"


@pytest.mark.parametrize("mismatched_device, kind, heading, detail, saved_license", [
    (False, "info", "离线授权导入成功", "本机授权有效至", "lic-import"),
    (True, "error", "离线授权导入失败", "当前设备不匹配", "lic-test"),
])
def test_controller_reports_the_import_result_with_an_existing_valid_license(
        issuer, tmp_path, monkeypatch, mismatched_device, kind, heading, detail, saved_license):
    from lushi import ui

    manager = activated(issuer)
    candidate = issuer["claims"](license_id="lic-import")
    if mismatched_device:
        candidate["device_id"] = "b" * 64
    path = tmp_path / "import.lushi-license"
    path.write_text(json.dumps(issuer["sign"](candidate)), encoding="utf-8")

    statuses, descriptions, dialogs = [], [], []
    control = SimpleNamespace(configure=lambda **_: None)
    app = SimpleNamespace(
        license_busy=False, running=False, closing=False, log_setup_busy=False,
        license_manager=manager, events=Queue(), start_button=control, license_actions=(control,),
        license_detail_var=SimpleNamespace(set=descriptions.append),
        license_expiry_var=SimpleNamespace(get=lambda: "2028-02-01 01:00:00"),
        _show_license=statuses.append, _update_log_setup_controls=lambda: None,
        after=lambda *_: None,
    )
    app._finish_license_action = lambda event: ui.App._finish_license_action(app, event)
    app._drain = lambda: ui.App._drain(app)
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **_: str(path))
    monkeypatch.setattr(ui.messagebox, "showinfo", lambda _, body, **kwargs: dialogs.append(("info", body, kwargs)))
    monkeypatch.setattr(ui.messagebox, "showerror", lambda _, body, **kwargs: dialogs.append(("error", body, kwargs)))

    ui.App._license_action(app, "import")
    completion = app.events.get(timeout=3)
    assert not dialogs
    app.events.put(completion)
    app._drain()

    assert not app.license_busy
    assert statuses[0]["valid"]
    assert manager.require_valid()["license_id"] == saved_license
    assert len(dialogs) == 1
    actual_kind, body, options = dialogs[0]
    assert (actual_kind, body) == (kind, heading)
    assert options["parent"] is app
    assert detail in options["detail"] and heading in descriptions[-1]


def test_import_of_old_signed_file_preserves_clock_rollback_protection(issuer, tmp_path):
    path = tmp_path / "earlier.lushi-license"
    path.write_text(json.dumps(issuer["sign"]()), encoding="utf-8")
    issuer["clock"].advance(600)
    activated(issuer)
    original = issuer["cache"].read_bytes()
    issuer["clock"].wall -= 121

    with pytest.raises(LicenseError) as exc:
        issuer["manager"]().import_offline(path)
    assert exc.value.code == "CLOCK_ROLLBACK"
    assert issuer["cache"].read_bytes() == original
    assert len(issuer["calls"]) == 1


def test_require_valid_does_not_use_network(issuer):
    manager = activated(issuer)
    issuer["clock"].advance(150)
    manager.require_valid()
    assert len(issuer["calls"]) == 1


def test_wrong_device_cannot_reuse_cache(issuer):
    activated(issuer)
    with pytest.raises(LicenseError) as exc:
        issuer["manager"](device_id="b" * 64).require_valid()
    assert exc.value.code == "DEVICE_MISMATCH"


def test_signed_lease_rejects_foreign_key(issuer):
    private = Ed25519PrivateKey.generate()
    lease = issuer["sign"]()
    raw = base64.urlsafe_b64decode(lease["payload"] + "=" * (-len(lease["payload"]) % 4))
    lease["signature"] = b64(private.sign(raw))
    manager = issuer["manager"](transport=lambda *_: {"lease": lease})
    with pytest.raises(LicenseError) as exc:
        manager.activate("LUSHI-TEST-CODE-123")
    assert exc.value.code == "SIGNATURE_INVALID"
    assert not issuer["cache"].exists()


def test_tampered_cache_payload_is_rejected(issuer):
    manager = activated(issuer)
    cached = json.loads(issuer["cache"].read_text())
    cached["lease"]["payload"] = b64(json.dumps(issuer["claims"](expires_at=1800006000)).encode())
    issuer["cache"].write_text(json.dumps(cached))
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "SIGNATURE_INVALID"


def test_issuer_pin_change_invalidates_cached_lease(issuer):
    manager = activated(issuer)
    value = json.loads(issuer["config"].read_text())
    value["public_key"] = b64(Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    issuer["config"].write_text(json.dumps(value))
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "ISSUER_PIN_MISMATCH"


def test_missing_embedded_pin_never_grants_access(issuer, monkeypatch):
    manager = activated(issuer)
    monkeypatch.setattr("lushi.issuer.PUBLIC_KEY_B64", "")
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "ISSUER_PIN_MISSING"


@pytest.mark.parametrize("change", [{"v": True}, {"v": 3}, {"issued_at": "1800000000"},
                                    {"expires_at": True}, {"refresh_after": 1800000400},
                                    {"v": 1, "refresh_after": 1800000100, "expires_at": 1800000000 + 8 * 86400},
                                    {"license_expires_at": 1800000200}, {"device_slot_id": ""}])
def test_invalid_signed_claims_fail_closed(issuer, change):
    manager = issuer["manager"](transport=lambda *_: {"lease": issuer["sign"](issuer["claims"](**change))})
    with pytest.raises(LicenseError):
        manager.activate("LUSHI-TEST-CODE-123")


def test_future_issued_time_rejected(issuer):
    issuer["clock"].advance(200)
    lease = issuer["sign"]()
    issuer["clock"].wall -= 200
    issuer["clock"].steady -= 200
    manager = issuer["manager"](transport=lambda *_: {"lease": lease})
    with pytest.raises(LicenseError) as exc:
        manager.activate("LUSHI-TEST-CODE-123")
    assert exc.value.code == "CLOCK_ERROR"


def test_hard_expiry_denies_automatic_operation(issuer):
    manager = cached_legacy(issuer)
    issuer["clock"].advance(300)
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "LEASE_EXPIRED"
    status = manager.status()
    assert not status["valid"]
    assert status["expires_at"] == 1800000300


def test_offline_authorization_can_be_issued_just_before_key_expiry(issuer):
    manager = issuer["manager"](transport=lambda *_: {"lease": issuer["sign"](issuer["claims"](
        refresh_after=1800000030, expires_at=1800000030, license_expires_at=1800000030))})
    manager.activate("LUSHI-TEST-CODE-123")
    assert manager.require_valid()
    issuer["clock"].advance(30)
    assert manager.status()["code"] == "LICENSE_EXPIRED"
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "LICENSE_EXPIRED"


def test_clock_rollback_detected_across_manager_restart(issuer):
    activated(issuer)
    issuer["clock"].wall -= 121
    with pytest.raises(LicenseError) as exc:
        issuer["manager"]().require_valid()
    assert exc.value.code == "CLOCK_ROLLBACK"


def test_monotonic_expiry_cannot_be_extended_by_small_clock_rollbacks(issuer):
    manager = cached_legacy(issuer)
    issuer["clock"].steady += 301
    issuer["clock"].wall -= 10
    with pytest.raises(LicenseError) as exc:
        manager.require_valid()
    assert exc.value.code == "LEASE_EXPIRED"


def test_legacy_upgrade_does_not_wait_for_old_refresh_deadline(issuer):
    manager = cached_legacy(issuer)
    issuer["clock"].advance(60)
    claims = manager.refresh_if_needed()
    assert len(issuer["calls"]) == 1
    assert issuer["calls"][-1][0].endswith("/v2/refresh")
    assert claims["issued_at"] == issuer["clock"].wall
    assert claims["v"] == 2
    assert "activation_code" not in issuer["calls"][-1][1]
    issuer["clock"].advance(86400)
    assert manager.refresh_if_needed() == claims
    assert len(issuer["calls"]) == 1


def test_expired_signed_lease_can_refresh_if_server_authorizes_it(issuer):
    manager = cached_legacy(issuer)
    issuer["clock"].advance(301)
    assert manager.refresh_if_needed()["expires_at"] > issuer["clock"].wall
    assert manager.require_valid()


def test_idle_controller_restores_expired_cached_lease_without_reactivation(issuer):
    from lushi.ui import App

    manager = cached_legacy(issuer)
    issuer["clock"].advance(301)
    actions = []
    statuses = []
    timers = []

    def renew(action):
        actions.append(action)
        manager.refresh_if_needed()

    app = SimpleNamespace(closing=False, running=False, license_busy=False, license_manager=manager,
                          after=lambda delay, callback: timers.append((delay, callback)),
                          _show_license=statuses.append, _license_action=renew)
    app._check_license_refresh = lambda: App._check_license_refresh(app)
    app._check_license_refresh()

    assert statuses[0]["code"] == "LEASE_EXPIRED"
    assert actions == ["auto_refresh"]
    assert issuer["calls"][-1][0].endswith("/v2/refresh")
    assert "activation_code" not in issuer["calls"][-1][1]
    assert manager.status()["valid"]
    assert manager.status()["license_expires_at"] == statuses[0]["license_expires_at"]
    assert len(timers) == 1


def test_temporary_network_failure_preserves_only_unexpired_lease(issuer):
    manager = cached_legacy(issuer)
    def offline(*_): raise LicenseNetworkError("无法连接授权服务", "NETWORK_ERROR")
    manager._transport = offline
    issuer["clock"].advance(110)
    assert manager.refresh_if_needed()["expires_at"] == 1800000300
    assert manager.status()["warning"]
    issuer["clock"].advance(191)
    with pytest.raises(LicenseError) as exc:
        manager.refresh_if_needed()
    assert exc.value.code == "LEASE_EXPIRED"


@pytest.mark.parametrize("code", ["LICENSE_REVOKED", "DEVICE_RESET", "UNKNOWN_LICENSE", "LICENSE_EXPIRED"])
def test_revocation_invalidates_previously_unexpired_cache(issuer, code):
    manager = activated(issuer)
    def denied(*_): raise LicenseError("拒绝刷新", code)
    manager._transport = denied
    with pytest.raises(LicenseError): manager.refresh_if_needed(force=True)
    assert not issuer["cache"].exists()
    with pytest.raises(LicenseError): manager.require_valid()
    with pytest.raises(LicenseError): issuer["manager"]().require_valid()


def test_refresh_cannot_silently_switch_license_or_slot(issuer):
    manager = activated(issuer)
    manager._transport = lambda *_: {"lease": issuer["sign"](issuer["claims"](device_slot_id="other-slot"))}
    with pytest.raises(LicenseError) as exc: manager.refresh_if_needed(force=True)
    assert exc.value.code == "INVALID_LEASE"
    assert manager.status()["valid"]


def test_duplicate_claim_fields_rejected_even_if_signed(issuer):
    raw = json.dumps(issuer["claims"]()).replace('"v": 2', '"v": 2, "v": 2').encode()
    manager = issuer["manager"](transport=lambda *_: {"lease": issuer["sign"](raw=raw)})
    with pytest.raises(LicenseError): manager.activate("LUSHI-TEST-CODE-123")


def test_new_activation_rejects_silent_legacy_credential(issuer):
    old = issuer["claims"](v=1, refresh_after=1800000100, expires_at=1800000300)
    manager = issuer["manager"](transport=lambda *_: {"lease": issuer["sign"](old)})
    with pytest.raises(LicenseError) as exc:
        manager.activate("LUSHI-TEST-CODE-123")
    assert exc.value.code == "ISSUER_UPGRADE_REQUIRED"
    assert not manager.cache_path.exists()


def test_http_errors_are_mapped_without_echoing_sensitive_content(monkeypatch):
    # Even a forced system proxy must not see loopback activation requests.
    monkeypatch.setattr("urllib.request.getproxies", lambda: {"http": "http://127.0.0.1:1"})
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda _: False)
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # Consume the POST body before closing the socket: unread input can
            # abort a Windows connection before the client receives the response.
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"code":"INVALID_ACTIVATION_CODE","message":"SECRET-RAW-ACTIVATION-CODE"}')
        def log_message(self, *_): pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(LicenseError) as exc:
            _post(f"http://127.0.0.1:{server.server_port}/v1/activate", {"activation_code": "SECRET-RAW-ACTIVATION-CODE"}, 2)
        assert exc.value.code == "INVALID_ACTIVATION_CODE"
        assert "SECRET" not in str(exc.value)
    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_http_redirects_never_forward_activation_credentials():
    class Handler(BaseHTTPRequestHandler):
        visited = []
        def do_POST(self):
            type(self).visited.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(307)
            self.send_header("Location", "/stolen")
            self.end_headers()
        def log_message(self, *_): pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(LicenseError) as exc:
            _post(f"http://127.0.0.1:{server.server_port}/v1/activate", {"activation_code": "SECRET"}, 2)
        assert exc.value.code == "SERVER_REDIRECT"
        assert Handler.visited == ["/v1/activate"]
    finally:
        server.shutdown(); server.server_close(); thread.join()


def test_client_server_activation_refresh_and_revocation_integration(tmp_path, monkeypatch):
    from license_server.service import LicenseService, initialize_database
    from license_server.http import create_server
    from license_server.protocol import public_key_string
    clock = Clock()
    private = Ed25519PrivateKey.generate()
    monkeypatch.setattr("lushi.issuer.PUBLIC_KEY_B64", public_key_string(private))
    db = tmp_path / "server/licenses.sqlite3"
    initialize_database(db)
    service = LicenseService(db, private, lease_seconds=300, refresh_seconds=60, clock=lambda: clock.wall)
    issued = service.issue(expires_at=clock.wall + 3600)
    server = create_server(service, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    config = tmp_path / "client/license-config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"server_url": f"http://127.0.0.1:{server.server_port}",
                                  "public_key": public_key_string(private)}))
    manager = LicenseManager(config, tmp_path / "client/runtime/license.json", device_id="a" * 64,
                             clock=lambda: clock.wall, monotonic=lambda: clock.steady)
    try:
        claims = manager.activate(issued["activation_code"])
        assert claims["license_id"] == issued["license_id"]
        assert manager.require_valid()
        assert claims["v"] == 2 and claims["expires_at"] == issued["expires_at"]
        clock.advance(61)
        assert manager.refresh_if_needed()["issued_at"] == claims["issued_at"]
        service.revoke(issued["license_id"])
        with pytest.raises(LicenseError) as exc: manager.refresh_if_needed(force=True)
        assert exc.value.code == "LICENSE_REVOKED"
        assert not manager.cache_path.exists()
        assert not manager.status()["valid"]
    finally:
        server.shutdown(); server.server_close(); thread.join()


@pytest.mark.parametrize("legacy", [False, True], ids=["new-key", "upgraded-cache"])
def test_offline_authorization_until_key_expiry_after_real_issuer_shutdown(tmp_path, monkeypatch, legacy):
    from license_server.http import create_server
    from license_server.protocol import public_key_string
    from license_server.service import LicenseService, initialize_database

    clock = Clock()
    private = Ed25519PrivateKey.generate()
    public = public_key_string(private)
    monkeypatch.setattr("lushi.issuer.PUBLIC_KEY_B64", public)
    db = tmp_path / "issuer.sqlite3"
    initialize_database(db)
    service = LicenseService(db, private, clock=lambda: clock.wall)
    issued = service.issue(expires_at=clock.wall + 365 * 86400)
    server = create_server(service, port=0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
    thread.start()
    config = tmp_path / "license-config.json"
    config.write_text(json.dumps({"server_url": f"http://127.0.0.1:{server.server_port}", "public_key": public}))
    cache = tmp_path / "runtime/license.json"

    def manager(**kwargs):
        return LicenseManager(config, cache, device_id="a" * 64, clock=lambda: clock.wall,
                              monotonic=lambda: clock.steady, **kwargs)

    try:
        client = manager()
        if legacy:
            envelope = service.activate(issued["activation_code"], client.device_id)["lease"]
            client._persist(envelope, client._config())
            original_slot = client.require_valid()["device_slot_id"]
            clock.advance(2 * 86400)
            assert client.status()["code"] == "LEASE_EXPIRED"
            claims = client.refresh_if_needed()
            assert claims["device_slot_id"] == original_slot
        else:
            claims = client.activate(issued["activation_code"])
        assert claims["v"] == 2
        assert claims["expires_at"] == claims["license_expires_at"] == issued["expires_at"]
        assert len(service.list_licenses(issued["license_id"])[0]["devices"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    def forbidden_network(*_):
        pytest.fail("Offline authorization attempted a network request")

    clock.advance(issued["expires_at"] - clock.wall - 1)
    restarted = manager(transport=forbidden_network)
    assert restarted.refresh_if_needed() == claims
    assert restarted.status()["valid"]
    clock.advance(1)
    assert restarted.status()["code"] == "LICENSE_EXPIRED"
    with pytest.raises(LicenseError) as exc:
        restarted.refresh_if_needed()
    assert exc.value.code == "LICENSE_EXPIRED"
