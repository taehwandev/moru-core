from __future__ import annotations

import datetime as dt
import email.utils
import ipaddress
import json
import math
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from figma_cli_arguments import _exact_figma_policy
from figma_native_probe import extraction_rows


API_BASE_URL = "https://api.figma.com/v1"
USER_AGENT = "moru-core-figma-handoff/1.0"
_API_ORIGIN = "https://api.figma.com"
_MAX_API_BYTES = 16 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_MAX_RETRY_DELAY_SECONDS = 8.0
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal")


class FigmaApi:
    """Authenticated Figma JSON access and isolated unsigned asset downloads."""

    def __init__(
        self,
        token: str,
        timeout: int,
        retries: int = 2,
        max_download_bytes: int = _MAX_DOWNLOAD_BYTES,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be greater than zero")
        if retries < 0:
            raise ValueError("retries must not be negative")
        if max_download_bytes <= 0:
            raise ValueError("max_download_bytes must be greater than zero")
        self._token = token
        self._timeout = timeout
        self._retries = retries
        self._max_download_bytes = max_download_bytes

    def get_json(self, url: str) -> dict[str, Any]:
        _validate_api_url(url)
        request = urllib.request.Request(
            url,
            headers={"X-Figma-Token": self._token, "User-Agent": USER_AGENT},
        )
        opener = urllib.request.build_opener(_SameOriginRedirectHandler())
        for attempt in range(self._retries + 1):
            try:
                with opener.open(request, timeout=self._timeout) as response:
                    payload = _read_limited(response, _MAX_API_BYTES)
                parsed = json.loads(payload.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("Figma API returned a non-object JSON response.")
                return parsed
            except urllib.error.HTTPError as error:
                if error.code in _RETRYABLE_STATUS and attempt < self._retries:
                    time.sleep(_retry_delay_seconds(_header(error.headers, "Retry-After"), attempt))
                    continue
                raise RuntimeError(f"Figma API failed ({error.code}).") from error
            except urllib.error.URLError as error:
                if attempt < self._retries:
                    time.sleep(_retry_delay_seconds(None, attempt))
                    continue
                raise RuntimeError("Figma API request failed (network error).") from error
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise RuntimeError("Figma API returned invalid JSON.") from error

        raise AssertionError("unreachable")

    def download(self, url: str, output_path: Path, expected_format: str | None = None) -> None:
        _validate_public_https_url(url)
        image_format = (expected_format or output_path.suffix.lstrip(".")).lower()
        if image_format == "jpeg":
            image_format = "jpg"
        if image_format not in {"png", "jpg", "svg", "pdf"}:
            raise RuntimeError("Unsupported rendered asset format.")

        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        opener = urllib.request.build_opener(_PublicHttpsRedirectHandler())
        for attempt in range(self._retries + 1):
            try:
                with opener.open(request, timeout=self._timeout) as response:
                    _validate_content_length(response, self._max_download_bytes)
                    _validate_content_type(response, image_format)
                    _stream_validated_file(
                        response,
                        output_path,
                        image_format,
                        self._max_download_bytes,
                    )
                return
            except urllib.error.HTTPError as error:
                if error.code in _RETRYABLE_STATUS and attempt < self._retries:
                    time.sleep(_retry_delay_seconds(_header(error.headers, "Retry-After"), attempt))
                    continue
                raise RuntimeError(f"Figma asset download failed ({error.code}).") from error
            except urllib.error.URLError as error:
                if attempt < self._retries:
                    time.sleep(_retry_delay_seconds(None, attempt))
                    continue
                raise RuntimeError("Figma asset download failed (network error).") from error
            except OSError as error:
                raise RuntimeError("Figma asset download failed (filesystem error).") from error


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _validate_api_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _PublicHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _validate_public_https_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.remove_header("X-Figma-Token")
        return redirected


def _api_url_guard_policy_python(mode: str, url: str) -> dict[str, Any]:
    deny = lambda host, port, err: {
        "allowed": False, "needs_dns_check": False, "hostname": host, "port": port, "error": err,
    }
    bad = any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in url)
    parsed = urllib.parse.urlsplit(url) if not bad else None
    try:
        raw_port = parsed.port if parsed is not None else None
    except ValueError:
        parsed, raw_port = None, None
    host = (parsed.hostname or "").lower().rstrip(".") if parsed is not None else ""
    scheme = parsed.scheme.lower() if parsed is not None else ""
    has_user = bool(parsed and (parsed.username or parsed.password or "@" in (parsed.netloc or "")))
    port = 443 if raw_port is None else raw_port
    if mode == "api_origin":
        err = "Figma API URL must use the trusted HTTPS origin."
        if parsed is None or not host or port <= 0:
            return deny(None, None, err)
        if scheme != "https" or has_user or host != "api.figma.com" or port != 443:
            return deny(host, port, err)
        return {"allowed": True, "needs_dns_check": False, "hostname": host, "port": port, "error": None}
    if mode == "public_asset":
        if parsed is None or not host or port <= 0:
            return deny(None, None, "Figma asset URL must be public HTTPS.")
        if scheme != "https" or has_user:
            return deny(host, port, "Figma asset URL must be public HTTPS.")
        if host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES):
            return deny(host, port, "Figma asset URL must not target a local host.")
        try:
            address = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return {"allowed": True, "needs_dns_check": True, "hostname": host, "port": port, "error": None}
        if not address.is_global:
            return deny(host, port, "Figma asset URL must not target a private address.")
        return {"allowed": True, "needs_dns_check": False, "hostname": host, "port": port, "error": None}
    raise ValueError(f"unsupported url guard mode: {mode}")


def _api_url_guard_policy(mode: str, url: str, *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-api-url-guard", {"mode": mode, "url": url},
        _api_url_guard_policy_python(mode, url), native=native,
    )


def _download_guard_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    fmt = payload["expected_format"].lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in {"png", "jpg", "svg", "pdf"}:
        return {"valid": False, "normalized_format": None, "error": "Unsupported rendered asset format."}
    raw_len = payload.get("content_length")
    if raw_len is not None:
        try:
            length = int(raw_len.strip())
        except ValueError:
            return {"valid": False, "normalized_format": fmt, "error": "Figma asset returned an invalid Content-Length."}
        if length < 0 or length > int(payload["max_download_bytes"]):
            return {"valid": False, "normalized_format": fmt, "error": "Figma asset exceeded the configured size limit."}
    raw_ct = payload.get("content_type")
    if raw_ct:
        media = raw_ct.split(";", 1)[0].strip().lower()
        allowed = {
            "png": {"image/png", "application/octet-stream"},
            "jpg": {"image/jpeg", "application/octet-stream"},
            "svg": {"image/svg+xml", "text/xml", "application/xml", "application/octet-stream"},
            "pdf": {"application/pdf", "application/octet-stream"},
        }[fmt]
        if media not in allowed:
            return {"valid": False, "normalized_format": fmt, "error": "Figma asset returned an unexpected content type."}
    return {"valid": True, "normalized_format": fmt, "error": None}


def _download_guard_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-api-download-guard", payload, _download_guard_policy_python(payload), native=native,
    )


def _validate_api_url(url: str) -> None:
    guard = _api_url_guard_policy("api_origin", url, native=False)
    if not guard["allowed"]:
        raise RuntimeError(guard["error"])


def _validate_public_https_url(url: str) -> None:
    guard = _api_url_guard_policy("public_asset", url, native=False)
    if not guard["allowed"]:
        raise RuntimeError(guard["error"])
    if guard["needs_dns_check"]:
        try:
            addresses = {
                ipaddress.ip_address(sockaddr[0])
                for _, _, _, _, sockaddr in socket.getaddrinfo(
                    guard["hostname"], guard["port"], type=socket.SOCK_STREAM
                )
            }
        except (OSError, ValueError) as error:
            raise RuntimeError("Figma asset host could not be resolved safely.") from error
        if not addresses or any(not candidate.is_global for candidate in addresses):
            raise RuntimeError("Figma asset URL must not target a private address.")


def _origin(parsed: urllib.parse.SplitResult) -> str:
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port
    if port in (None, 443):
        return f"https://{host}"
    return f"https://{host}:{port}"


def _retry_delay_seconds(retry_after: str | None, attempt: int) -> float:
    seconds = None
    if retry_after:
        try:
            seconds = float(retry_after)
        except ValueError:
            try:
                retry_at = email.utils.parsedate_to_datetime(retry_after)
            except (TypeError, ValueError, IndexError, OverflowError):
                retry_at = None
            if retry_at is not None:
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=dt.timezone.utc)
                seconds = (retry_at - dt.datetime.now(dt.timezone.utc)).total_seconds()
    if seconds is None or math.isfinite(seconds):
        native = extraction_rows(
            "figma-retry-delay", [seconds, attempt, _MAX_RETRY_DELAY_SECONDS], __file__
        )
        if (native is not None and len(native) == 1 and type(native[0]) in (int, float)
                and 0.0 <= native[0] <= _MAX_RETRY_DELAY_SECONDS):
            return float(native[0])
    fallback = min(1.5 * (attempt + 1), _MAX_RETRY_DELAY_SECONDS)
    delay = fallback if seconds is None else max(seconds, fallback)
    return max(0.0, min(delay, _MAX_RETRY_DELAY_SECONDS))


def _read_limited(response: Any, limit: int) -> bytes:
    payload = response.read(limit + 1)
    if len(payload) > limit:
        raise RuntimeError("Figma response exceeded the configured size limit.")
    return payload


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    value = headers.get(name)
    return str(value) if value is not None else None


def _validate_content_length(response: Any, limit: int) -> None:
    guard = _download_guard_policy({
        "expected_format": "png", "content_length": _header(getattr(response, "headers", None), "Content-Length"),
        "content_type": None, "max_download_bytes": limit,
    }, native=False)
    if not guard["valid"]:
        raise RuntimeError(guard["error"])


def _validate_content_type(response: Any, image_format: str) -> None:
    guard = _download_guard_policy({
        "expected_format": image_format, "content_length": None,
        "content_type": _header(getattr(response, "headers", None), "Content-Type"),
        "max_download_bytes": _MAX_DOWNLOAD_BYTES,
    }, native=False)
    if not guard["valid"]:
        raise RuntimeError(guard["error"])


def _stream_validated_file(response: Any, output_path: Path, image_format: str, limit: int) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{os.getpid()}.part")
    total = 0
    prefix = bytearray()
    try:
        with temporary.open("wb") as handle:
            while True:
                chunk = response.read(min(64 * 1024, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise RuntimeError("Figma asset exceeded the configured size limit.")
                if len(prefix) < 512:
                    prefix.extend(chunk[: 512 - len(prefix)])
                handle.write(chunk)
        if total == 0 or not _matches_signature(bytes(prefix), image_format):
            raise RuntimeError("Figma asset content did not match the requested format.")
        temporary.replace(output_path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _matches_signature(prefix: bytes, image_format: str) -> bool:
    if len(prefix) <= 512:
        native = extraction_rows("figma-asset-signature", [list(prefix), image_format], __file__)
        if native is not None and len(native) == 1 and type(native[0]) is bool:
            return native[0]
    if image_format == "png":
        return prefix.startswith(b"\x89PNG\r\n\x1a\n")
    if image_format == "jpg":
        return prefix.startswith(b"\xff\xd8\xff")
    if image_format == "pdf":
        return prefix.startswith(b"%PDF-")
    text = prefix.lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    return text.startswith(b"<svg") or (text.startswith(b"<?xml") and b"<svg" in text)
