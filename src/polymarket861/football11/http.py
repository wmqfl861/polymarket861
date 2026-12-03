"""Bounded GET requests. Credentials are confined to the BSD origin."""

import errno
import json
import socket
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit
from urllib.request import getproxies, proxy_bypass

import httpx

from ..store import iso, instant
from . import storage

ORIGINS = {
    "bsd": "https://sports.bzzoiro.com",
    "gamma": "https://gamma-api.polymarket.com",
    "clob": "https://clob.polymarket.com",
}
MAX_BYTES = 32 * 1024 * 1024


def _transport_error(exc):
    # Select from fixed classes only. Exception messages can contain URLs and proxy details.
    for cls, code in (
        (httpx.ConnectTimeout, "connect_timeout"), (httpx.ReadTimeout, "read_timeout"),
        (httpx.WriteTimeout, "write_timeout"), (httpx.PoolTimeout, "pool_timeout"),
        (httpx.TimeoutException, "transport_timeout"), (httpx.ProxyError, "proxy_error"),
        (httpx.ProtocolError, "protocol_error"), (httpx.DecodingError, "content_decoding_error"),
    ):
        if isinstance(exc, cls):
            return code
    cause = exc
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLError):
            return "tls_error"
        if isinstance(cause, socket.gaierror):
            return "name_resolution_error"
        if isinstance(cause, ConnectionRefusedError):
            return "connection_refused"
        if isinstance(cause, OSError) and cause.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            return "network_unreachable"
        cause = cause.__cause__
    for cls, code in (
        (httpx.ConnectError, "connect_error"), (httpx.ReadError, "read_error"),
        (httpx.WriteError, "write_error"), (httpx.CloseError, "close_error"),
        (TimeoutError, "transport_timeout"), (OSError, "os_error"),
    ):
        if isinstance(exc, cls):
            return code
    return "http_transport_error"


def client():
    proxies = getproxies()
    verify = ssl.create_default_context()
    mounts = {}
    for origin in ORIGINS.values():
        host = urlsplit(origin).hostname
        proxy = (
            None if proxy_bypass(host) else proxies.get("https") or proxies.get("all")
        )
        mounts[origin] = httpx.HTTPTransport(
            verify=verify, proxy=proxy, trust_env=False
        )
    return httpx.Client(
        timeout=httpx.Timeout(12.0, connect=6.0),
        mounts=mounts,
        trust_env=False,
        verify=verify,
        follow_redirects=False,
    )


@dataclass
class Sample:
    id: int
    state: str
    at: str
    data: object = None
    date: str | None = None
    requested_at: str | None = None
    age: str | None = None
    transport_error: str | None = None


class Reader:
    def __init__(self, db, client, key=None, clock=None):
        self.db, self.client, self.key = db, client, key
        self.clock = clock or (lambda: datetime.now(UTC))

    def get(self, source, subject, path, params=None):
        if not path.startswith("/") or path.startswith("//") or "?" in path:
            raise ValueError("expected a fixed API path")
        url = ORIGINS[source] + path
        if params:
            url += "?" + urlencode(params)
        start = iso(self.clock())
        headers = {
            "Accept": "application/json",
            "User-Agent": "polymarket861-football11/1",
            "Cache-Control": "no-cache",
        }
        state, status, date, age, body, parsed = "ok", None, None, None, None, None
        transport_error = None
        if source == "bsd":
            state = (
                (storage.retry_local(f"{subject} quota", storage.budget, self.db, start) or "ok")
                if self.key
                else "missing_credentials"
            )
            if self.key:
                headers["Authorization"] = "Token " + self.key
        if state == "ok":
            try:
                with self.client.stream(
                    "GET", url, headers=headers, follow_redirects=False
                ) as response:
                    status, date = response.status_code, response.headers.get("date")
                    age = response.headers.get("age")
                    if status == 429:
                        state = "rate_limited"
                        if source == "bsd":
                            value = response.headers.get("retry-after", "60")
                            try:
                                delay = (
                                    int(value)
                                    if value.isdigit()
                                    else (
                                        parsedate_to_datetime(value) - instant(start)
                                    ).total_seconds()
                                )
                            except (ValueError, OverflowError, TypeError):
                                delay = 60
                            storage.retry_local(f"{subject} rate-limit pause", storage.pause, self.db, start, delay)
                    elif status != 200:
                        state = {
                            401: "unauthorized",
                            403: "forbidden",
                            404: "not_found",
                        }.get(status, "http_error")
                    else:
                        buf = bytearray()
                        for chunk in response.iter_bytes():
                            if len(buf) + len(chunk) > MAX_BYTES:
                                state = "response_too_large"
                                break
                            buf.extend(chunk)
                        if state == "ok":
                            body = bytes(buf)
                            try:
                                parsed = json.loads(body)
                            except (ValueError, UnicodeError):
                                state = "invalid_json"
            except (httpx.HTTPError, OSError) as exc:
                state = "network_error"
                transport_error = _transport_error(exc)
        end = iso(self.clock())
        # Hold on to this response and its clocks until its local transaction completes.
        rid = storage.retry_local(
            f"{subject} receipt", storage.receipt, self.db, source, subject, url, start, end, status, state, date, body,
            http_headers={"age": age}, transport_error=transport_error,
        )
        return Sample(rid, state, end, parsed, date, start, age, transport_error)
