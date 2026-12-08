"""Device-bound signed leases. Only the issuer's public key ships with the client."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import plistlib
import re
import ssl
import subprocess
import tempfile
import threading
import time
from urllib import error, parse, request
import uuid

from . import __version__
from . import issuer
from .config import DATA, RESOURCE_ROOT


OFFLINE_LEASE_VERSION = 2


class LicenseError(RuntimeError):
    def __init__(self, message: str, code: str = "LICENSE_ERROR"):
        super().__init__(message)
        self.code = code


class LicenseNetworkError(LicenseError):
    pass


ERROR_MESSAGES = {
    "LICENSE_REVOKED": "此授权已被停用，请联系发行方。",
    "LICENSE_EXPIRED": "授权有效期已结束，请续期后刷新。",
    "DEVICE_RESET": "此设备的授权席位已重置，请重新激活。",
    "DEVICE_MISMATCH": "授权租约与当前设备不匹配，请在本机重新激活。",
    "UNKNOWN_LICENSE": "授权记录不存在，请联系发行方。",
    "DEVICE_LIMIT_REACHED": "已达到授权设备数量上限，请联系发行方管理设备。",
    "INVALID_ACTIVATION_CODE": "激活码无效，请检查后重新输入。",
    "INVALID_LEASE": "授权凭证无效，请重新激活。",
    "INVALID_REQUEST": "授权请求未通过校验，请更新客户端或联系发行方。",
    "RATE_LIMITED": "授权请求过于频繁，请稍后再试。",
    "STORAGE_BUSY": "授权服务暂时繁忙，请稍后重试。",
    "INTERNAL_ERROR": "授权服务暂时无法处理请求，请稍后重试。",
}
REVOKING_CODES = {"LICENSE_REVOKED", "LICENSE_EXPIRED", "DEVICE_RESET", "DEVICE_MISMATCH",
                  "UNKNOWN_LICENSE", "INVALID_LEASE"}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _decode(value: str, expected: int | None = None) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
        raise ValueError("invalid base64url")
    data = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if expected is not None and len(data) != expected:
        raise ValueError("invalid byte length")
    return data


def device_identifier() -> str:
    """Send only a namespaced digest, never a machine GUID, username or password."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
                raw = str(winreg.QueryValueEx(handle, "MachineGuid")[0]).strip().lower()
            if not raw:
                raise ValueError("empty machine identifier")
        except (OSError, ValueError) as exc:
            raise LicenseError("无法读取本机设备编号，请联系发行方。", "DEVICE_UNAVAILABLE") from exc
    elif platform.system() == "Darwin":
        try:
            result = subprocess.run(
                ["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOPlatformExpertDevice"],
                check=True, capture_output=True, timeout=5,
            )
            hardware_id = plistlib.loads(result.stdout)[0]["IOPlatformUUID"]
            identity = uuid.UUID(hardware_id)
            if identity.int in (0, 2**128 - 1):
                raise ValueError("unavailable hardware identifier")
            raw = "macos:" + str(identity)
        except (OSError, subprocess.SubprocessError, TypeError, KeyError, IndexError,
                ValueError, AttributeError, plistlib.InvalidFileException) as exc:
            raise LicenseError("无法读取 Mac 的硬件设备编号，请检查系统信息后重试。", "DEVICE_UNAVAILABLE") from exc
    else:
        # Cross-platform verification/tests use a stable OS machine ID when available.
        machine_id = Path("/etc/machine-id")
        raw = machine_id.read_text().strip() if machine_id.is_file() else f"{platform.node()}:{uuid.getnode()}"
    return hashlib.sha256(("lushi-license-device-v1\0" + raw).encode("utf-8")).hexdigest()


def validate_server_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise LicenseError("授权服务地址配置无效。", "CONFIG_INVALID")
    try:
        parsed = parse.urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        if not host or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            raise ValueError("invalid URL")
        loopback = host.lower() == "localhost"
        try:
            loopback = loopback or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise ValueError("HTTPS required")
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("invalid port")
        if "\\" in value or any(ord(c) < 33 for c in value):
            raise ValueError("invalid URL characters")
    except (ValueError, TypeError) as exc:
        raise LicenseError("授权服务必须使用 HTTPS；HTTP 仅允许本机回环测试地址。", "CONFIG_INVALID") from exc
    return value.rstrip("/")


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Credentials/leases must never be redirected to a different destination.
        raise LicenseError("授权服务返回了重定向，请检查发行配置。", "SERVER_REDIRECT")


def _post(url: str, body: dict, timeout: float) -> dict:
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = request.Request(url, data=encoded, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"Lushi/{__version__}",
    })
    handlers = [_NoRedirect(), request.HTTPSHandler(context=ssl.create_default_context())]
    host = parse.urlsplit(url).hostname or ""
    loopback = host.lower() == "localhost"
    try:
        loopback = loopback or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if loopback:
        # Local activation codes must never be forwarded by HTTP_PROXY or a system proxy.
        handlers.insert(0, request.ProxyHandler({}))
    opener = request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as response:
            data = response.read(65537)
        if len(data) > 65536:
            raise LicenseError("授权服务响应过大。", "INVALID_RESPONSE")
        result = json.loads(data, object_pairs_hook=_object)
        if not isinstance(result, dict):
            raise ValueError("response must be an object")
        return result
    except error.HTTPError as exc:
        code = ""
        try:
            document = json.loads(exc.read(65536), object_pairs_hook=_object)
            if isinstance(document, dict) and isinstance(document.get("code"), str):
                code = document["code"]
        except (ValueError, OSError):
            pass
        # Never include a response body or request URL in a user-visible exception.
        if exc.code == 404 and code in ("", "NOT_FOUND"):
            raise LicenseNetworkError("授权服务需升级后才能签发离线授权。", "ISSUER_UPGRADE_REQUIRED") from None
        message = ERROR_MESSAGES.get(code, "授权服务拒绝了请求，请联系发行方。")
        cls = LicenseNetworkError if exc.code == 429 or exc.code >= 500 else LicenseError
        raise cls(message, code or f"HTTP_{exc.code}") from None
    except (error.URLError, TimeoutError, OSError):
        raise LicenseNetworkError("无法连接授权服务，请检查网络后重试。", "NETWORK_ERROR") from None
    except (ValueError, UnicodeError):
        raise LicenseError("授权服务响应格式无效。", "INVALID_RESPONSE") from None


class LicenseManager:
    """Strict by default: absence of issuer config or a valid lease never grants access.

    require_valid() checks the cached signature and expiry without network I/O.
    refresh_if_needed() upgrades legacy credentials or handles an explicit refresh.
    Observe/diagnose modes can omit this gate. The injected transport/clock/device
    parameters exist for isolated tests; no environment variable bypass is used.
    """
    def __init__(self, config_path: Path | None = None, cache_path: Path | None = None, *,
                 device_id: str | None = None, clock=None, monotonic=None, transport=None, timeout=8.0):
        self.config_path = Path(config_path) if config_path is not None else RESOURCE_ROOT / "license-config.json"
        self.cache_path = Path(cache_path) if cache_path is not None else DATA / "license.json"
        self._device = device_id
        self._clock = clock or time.time
        self._monotonic = monotonic or time.monotonic
        self._transport = transport or _post
        self.timeout = min(30.0, max(1.0, float(timeout)))
        self._wall_anchor = self._clock()
        self._mono_anchor = self._monotonic()
        self._last_persisted = 0.0
        self._next_refresh = 0.0
        self._lock = threading.RLock()
        self.last_warning = ""

    @property
    def device_id(self):
        if self._device is None:
            self._device = device_identifier()
        if not isinstance(self._device, str) or not re.fullmatch(r"[0-9a-f]{64}", self._device):
            raise LicenseError("设备编号格式无效。", "DEVICE_UNAVAILABLE")
        return self._device

    def _now(self):
        wall = float(self._clock())
        steady = self._wall_anchor + max(0.0, self._monotonic() - self._mono_anchor)
        if not math.isfinite(wall) or not math.isfinite(steady):
            raise LicenseError("本机时间异常，请校准系统时间。", "CLOCK_ERROR")
        return max(wall, steady)

    def _config(self):
        try:
            if self.config_path.stat().st_size > 16384:
                raise ValueError("oversized config")
            config = json.loads(self.config_path.read_text(encoding="utf-8-sig"), object_pairs_hook=_object)
            server_url = validate_server_url(config["server_url"])
            public_key = _decode(config["public_key"], 32)
        except FileNotFoundError:
            raise LicenseError("此安装包尚未配置授权服务，请联系发行方获取正式配置。", "NOT_CONFIGURED") from None
        except LicenseError:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            raise LicenseError("授权发行配置无效，请联系发行方。", "CONFIG_INVALID") from None
        try:
            embedded_key = _decode(issuer.PUBLIC_KEY_B64, 32)
        except (AttributeError, ValueError, TypeError):
            raise LicenseError("此安装包缺少有效发行公钥，请重新安装正式客户端。", "ISSUER_PIN_MISSING") from None
        if not hmac.compare_digest(public_key, embedded_key):
            raise LicenseError("授权配置的公钥与客户端发行方不一致，请使用原始发行配置。", "ISSUER_PIN_MISMATCH")
        return {"server_url": server_url, "public_key": public_key,
                "pin": hashlib.sha256(public_key).hexdigest()}

    def _cache(self, config):
        try:
            if self.cache_path.stat().st_size > 65536:
                raise ValueError("oversized cache")
            cached = json.loads(self.cache_path.read_text(encoding="utf-8"), object_pairs_hook=_object)
            if (not isinstance(cached, dict) or cached.get("v") != 1
                    or cached.get("server_url") != config["server_url"] or cached.get("public_key_sha256") != config["pin"]):
                raise ValueError("cache issuer mismatch")
            seen = cached.get("last_seen_at", 0)
            if not isinstance(seen, (int, float)) or isinstance(seen, bool) or not math.isfinite(seen):
                raise ValueError("invalid cached clock")
            if self._clock() < seen - 120:
                raise LicenseError("本机时间早于上次授权检查，请校准时间后联网刷新。", "CLOCK_ROLLBACK")
            return cached
        except FileNotFoundError:
            raise LicenseError("尚未激活，请在“授权激活”页导入授权文件或输入激活码。", "NOT_ACTIVATED") from None
        except LicenseError:
            raise
        except (OSError, ValueError, TypeError):
            raise LicenseError("本机授权缓存无效，请重新激活。", "INVALID_CACHE") from None

    def _verify(self, envelope, config, *, allow_expired=False):
        try:
            if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
                raise ValueError("invalid envelope")
            raw = _decode(envelope["payload"])
            signature = _decode(envelope["signature"], 64)
            if len(raw) > 16384:
                raise ValueError("oversized payload")
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            from cryptography.exceptions import InvalidSignature
            try:
                Ed25519PublicKey.from_public_bytes(config["public_key"]).verify(signature, raw)
            except InvalidSignature:
                raise LicenseError("授权签名校验失败，请获取正确的发行配置或重新激活。", "SIGNATURE_INVALID") from None
            claims = json.loads(raw, object_pairs_hook=_object)
            version = claims.get("v") if isinstance(claims, dict) else None
            if type(version) is not int or version not in (1, OFFLINE_LEASE_VERSION):
                raise ValueError("unsupported version")
            for field in ("license_id", "device_slot_id", "plan"):
                if not isinstance(claims.get(field), str) or not 1 <= len(claims[field]) <= 128:
                    raise ValueError("invalid identity field")
            for field in ("issued_at", "refresh_after", "expires_at", "license_expires_at"):
                if type(claims.get(field)) is not int or claims[field] < 0:
                    raise ValueError("invalid time field")
            issued, refresh, expiry, license_expiry = (claims[k] for k in
                                                      ("issued_at", "refresh_after", "expires_at", "license_expires_at"))
            if not issued <= refresh <= expiry <= license_expiry <= 253402300799 or issued >= expiry:
                raise ValueError("invalid time ordering")
            if version == 1 and expiry - issued > 7 * 86400:
                raise ValueError("legacy lease exceeds maximum duration")
            if version == OFFLINE_LEASE_VERSION and not refresh == expiry == license_expiry:
                raise ValueError("offline credential must end at the license expiry")
            if claims.get("device_id") != self.device_id:
                raise LicenseError(ERROR_MESSAGES["DEVICE_MISMATCH"], "DEVICE_MISMATCH")
            now = self._now()
            if issued > now + 120:
                raise LicenseError("授权签发时间晚于本机时间，请校准系统时间。", "CLOCK_ERROR")
            if not allow_expired and now >= expiry:
                if now >= license_expiry:
                    raise LicenseError(ERROR_MESSAGES["LICENSE_EXPIRED"], "LICENSE_EXPIRED")
                raise LicenseError("旧版授权需要连接授权服务升级一次。", "LEASE_EXPIRED")
            return claims
        except LicenseError:
            raise
        except ImportError:
            raise LicenseError("授权校验组件缺失，请重新安装完整客户端。", "CRYPTO_UNAVAILABLE") from None
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise LicenseError("授权凭证格式或时间范围无效，请重新激活。", "INVALID_LEASE") from None

    def _persist(self, envelope, config):
        cache = {"v": 1, "lease": envelope, "server_url": config["server_url"],
                 "public_key_sha256": config["pin"], "last_seen_at": int(self._now())}
        temp = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.cache_path.parent,
                                             prefix=".license-", suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                json.dump(cache, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(self.cache_path)
            self._last_persisted = self._monotonic()
        except OSError:
            raise LicenseError("无法保存本机授权，请检查运行目录的写入权限。", "CACHE_WRITE_ERROR") from None
        finally:
            if temp and temp.exists():
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _invalidate(self):
        try:
            self.cache_path.unlink(missing_ok=True)
        except OSError:
            # A read-only invalidated cache must not remain usable within this manager.
            pass
        self._revoked = True

    def require_valid(self) -> dict:
        with self._lock:
            if getattr(self, "_revoked", False):
                raise LicenseError("授权已被服务端拒绝，请重新激活。", "LICENSE_REVOKED")
            config = self._config()
            cached = self._cache(config)
            claims = self._verify(cached.get("lease"), config)
            if self._monotonic() - self._last_persisted >= 60:
                self._persist(cached["lease"], config)
            return claims.copy()

    def _verify_issued_lease(self, response, config):
        envelope = response.get("lease") if isinstance(response, dict) else None
        claims = self._verify(envelope, config)
        if claims["v"] != OFFLINE_LEASE_VERSION:
            raise LicenseError("授权服务需升级后才能签发离线授权。", "ISSUER_UPGRADE_REQUIRED")
        return envelope, claims

    def _save_activation(self, envelope, config, claims):
        self._persist(envelope, config)
        self._revoked = False
        self.last_warning = ""
        self._next_refresh = 0.0
        return claims.copy()

    def import_offline(self, path: Path) -> dict:
        """Import an issuer-signed v2 credential for this device."""
        try:
            with Path(path).open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("oversized credential")
            envelope = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object)
        except (OSError, ValueError, RecursionError):
            raise LicenseError("无法读取授权文件，请选择发行方提供的 .lushi-license 文件。", "INVALID_LICENSE_FILE") from None
        with self._lock:
            config = self._config()
            claims = self._verify(envelope, config)
            if claims["v"] != OFFLINE_LEASE_VERSION:
                raise LicenseError("请选择全期离线授权文件。", "INVALID_LEASE")
            try:
                self._cache(config)
            except LicenseError as exc:
                if exc.code == "CLOCK_ROLLBACK":
                    raise
            return self._save_activation(envelope, config, claims)

    def activate(self, activation_code: str) -> dict:
        if not isinstance(activation_code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", activation_code.strip()):
            raise LicenseError("请输入完整激活码，不要包含空格。", "INVALID_ACTIVATION_CODE")
        with self._lock:
            config = self._config()
            response = self._transport(config["server_url"] + "/v2/activate", {
                "activation_code": activation_code.strip(), "device_id": self.device_id, "client_version": __version__,
            }, self.timeout)
            envelope, claims = self._verify_issued_lease(response, config)
            return self._save_activation(envelope, config, claims)

    def refresh_if_needed(self, *, force=False) -> dict:
        with self._lock:
            if getattr(self, "_revoked", False):
                raise LicenseError("授权已被服务端拒绝，请重新激活。", "LICENSE_REVOKED")
            config = self._config()
            cached = self._cache(config)
            claims = self._verify(cached.get("lease"), config, allow_expired=True)
            now = self._now()
            if not force and (claims["v"] == OFFLINE_LEASE_VERSION or now >= claims["license_expires_at"]
                              or self._monotonic() < self._next_refresh):
                return self.require_valid()
            try:
                response = self._transport(config["server_url"] + "/v2/refresh",
                                           {"lease": cached["lease"], "device_id": self.device_id,
                                            "client_version": __version__}, self.timeout)
            except LicenseNetworkError as exc:
                self.last_warning = str(exc)
                self._next_refresh = self._monotonic() + 60
                if force:
                    raise
                return self.require_valid()
            except LicenseError as exc:
                if exc.code in REVOKING_CODES:
                    self._invalidate()
                raise
            envelope, fresh = self._verify_issued_lease(response, config)
            if (fresh["license_id"] != claims["license_id"] or fresh["device_slot_id"] != claims["device_slot_id"]
                    or fresh["issued_at"] < claims["issued_at"]):
                raise LicenseError("授权服务返回的凭证与本机授权不匹配。", "INVALID_LEASE")
            self._persist(envelope, config)
            self.last_warning = ""
            self._next_refresh = 0.0
            return fresh.copy()

    def status(self) -> dict:
        result = {"valid": False, "configured": False, "message": "", "device_id": "",
                  "license_id": "", "plan": "", "expires_at": None, "license_expires_at": None,
                  "refresh_after": None, "lease_version": None, "warning": self.last_warning}
        try:
            result["device_id"] = self.device_id
            config = self._config()
            result.update(configured=True, server_url=config["server_url"], public_key_pin=config["pin"])
            cached = self._cache(config)
            claims = self._verify(cached.get("lease"), config, allow_expired=True)
            result.update({k: claims[k] for k in ("license_id", "plan", "expires_at", "license_expires_at", "refresh_after")})
            result["lease_version"] = claims["v"]
            self.require_valid()
            message = ("授权有效，可离线使用至授权到期。" if claims["v"] == OFFLINE_LEASE_VERSION
                       else "旧版授权有效，连接授权服务可升级为全期离线授权。")
            result.update(valid=True, message=message, code="VALID")
        except LicenseError as exc:
            result.update(message=str(exc), code=exc.code)
        return result
