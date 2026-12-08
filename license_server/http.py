"""Bounded JSON API; local HTTP backend or explicit TLS. No administrator routes."""
from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import socket
import sqlite3
import ssl
import threading
import time

from .protocol import canonical_json, strict_json
from .service import LicenseError, LicenseService

MAX_BODY = 16384
ROUTES = {"/v1/activate": (1, "activate"), "/v1/refresh": (1, "refresh"),
          "/v2/activate": (2, "activate"), "/v2/refresh": (2, "refresh")}


class RateLimiter:
    def __init__(self, requests=60, seconds=60, max_clients=4096):
        if requests < 1 or seconds < 1:
            raise ValueError("Rate limit must be positive")
        self.requests, self.seconds, self.max_clients = requests, seconds, max_clients
        self.clients = {}
        self.lock = threading.Lock()

    def allow(self, client, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            for key in list(self.clients):
                samples = self.clients[key]
                while samples and samples[0] <= now-self.seconds:
                    samples.popleft()
                if not samples:
                    del self.clients[key]
            if client not in self.clients:
                if len(self.clients) >= self.max_clients:
                    return False
                self.clients[client] = deque()
            samples = self.clients[client]
            if len(samples) >= self.requests:
                return False
            samples.append(now)
            return True


class LicenseHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address, service, *, requests_per_minute=60, max_workers=32):
        self.service = service
        self.limiter = RateLimiter(requests_per_minute)
        self.slots = threading.BoundedSemaphore(max_workers)
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "LushiLicense/1"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def setup(self):
        if isinstance(self.request, ssl.SSLSocket):
            # Run TLS handshakes in the bounded worker with its socket timeout,
            # never in the server's accept loop.
            self.request.do_handshake()
        super().setup()

    def log_message(self, format, *args):
        # Never write raw paths, request bodies, codes, or lease credentials to logs.
        pass

    def respond(self, status, body):
        data = canonical_json(body)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        if status == 429:
            self.send_header("Retry-After", "60")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"status": "ok", "protocol": 1, "lease_versions": [1, 2]})
        else:
            self.respond(404, {"code": "NOT_FOUND", "message": "Endpoint not found"})

    def do_OPTIONS(self):
        self.respond(405, {"code": "METHOD_NOT_ALLOWED", "message": "Method not allowed"})

    def do_POST(self):
        try:
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                raise LicenseError("INVALID_REQUEST", "A single Content-Length is required")
            try:
                length = int(self.headers["Content-Length"])
            except (ValueError, TypeError) as exc:
                raise LicenseError("INVALID_REQUEST", "Invalid request length") from exc
            # An early close with an unread POST body can discard the response
            # on Windows (WSAECONNABORTED). Consume bounded, framed input before
            # rejecting it; never wait for an arbitrarily large declared body.
            raw = self.rfile.read(min(max(length, 0), MAX_BODY+1))
            route = ROUTES.get(self.path)
            if route is None:
                raise LicenseError("NOT_FOUND", "Endpoint not found", 404)
            version, action = route
            if self.headers.get("Origin"):
                raise LicenseError("ORIGIN_NOT_ALLOWED", "Browser-origin requests are not accepted", 403)
            if not self.server.limiter.allow(self.client_address[0]):
                raise LicenseError("RATE_LIMITED", "Request limit reached; retry later", 429)
            if not 1 <= length <= MAX_BODY:
                raise LicenseError("INVALID_REQUEST", "Request body is too large or empty", 413)
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise LicenseError("INVALID_REQUEST", "Content-Type must be application/json", 415)
            if len(raw) != length:
                raise LicenseError("INVALID_REQUEST", "Incomplete request body")
            try:
                data = strict_json(raw)
            except (ValueError, UnicodeError, RecursionError) as exc:
                raise LicenseError("INVALID_REQUEST", "Invalid JSON body") from exc
            if not isinstance(data, dict):
                raise LicenseError("INVALID_REQUEST", "Request body must be an object")
            if action == "activate":
                allowed, required = {"activation_code", "device_id", "client_version"}, {"activation_code", "device_id"}
            else:
                allowed, required = {"lease", "device_id", "client_version"}, {"lease", "device_id"}
            if not required <= set(data) <= allowed:
                raise LicenseError("INVALID_REQUEST", "Request fields do not match the protocol")
            client_version = data.get("client_version", "")
            if action == "activate":
                result = self.server.service.activate(data["activation_code"], data["device_id"], client_version,
                                                      lease_version=version)
            else:
                result = self.server.service.refresh(data["lease"], data["device_id"], client_version,
                                                     lease_version=version)
            self.respond(200, result)
        except LicenseError as error:
            self.respond(error.status, error.body())
        except (socket.timeout, TimeoutError):
            self.respond(408, {"code": "REQUEST_TIMEOUT", "message": "Request timed out"})
        except sqlite3.OperationalError:
            self.respond(503, {"code": "STORAGE_BUSY", "message": "Licensing storage is temporarily unavailable"})
        except Exception:
            self.respond(500, {"code": "INTERNAL_ERROR", "message": "Licensing service failed"})


def create_server(service: LicenseService, *, host="127.0.0.1", port=8766,
                  certfile=None, keyfile=None, requests_per_minute=60):
    if host == "localhost":
        host = "127.0.0.1"
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError as exc:
        raise ValueError("Bind host must be a literal IP address or localhost") from exc
    if bool(certfile) != bool(keyfile):
        raise ValueError("Both TLS certificate and TLS key are required")
    if not loopback and not certfile:
        raise ValueError("Plain HTTP may bind only to a loopback address; use TLS for external binding")
    context = None
    if certfile:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile, keyfile)
    server = LicenseHTTPServer((host, port), service, requests_per_minute=requests_per_minute)
    if context:
        try:
            server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        except Exception:
            server.server_close()
            raise
    return server
