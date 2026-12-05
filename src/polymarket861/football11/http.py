"""Bounded public observations and BSD schedule reads."""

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

from ..store import canonical, iso, instant
from . import storage

ORIGINS = {
    "asa": "https://app.americansocceranalysis.com",
    "bsd": "https://sports.bzzoiro.com",
    "gamma": "https://gamma-api.polymarket.com",
    "clob": "https://clob.polymarket.com",
    "resolution": "https://data-api.polymarket.com",
    "wiki_score": "https://en.wikipedia.org",
}
GDELT_ARTICLE_LIST = "https://data.gdeltproject.org/gdeltv3/gal/feed.rss"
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
    for origin in (*ORIGINS.values(), "https://" + urlsplit(GDELT_ARTICLE_LIST).netloc):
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

    def get(self, source, subject, path, params=None, *, request_clock=None):
        return self._read(source, subject, path, params=params, request_clock=request_clock)

    def books(self, subject, tokens, *, request_clock=None):
        """Read one anonymous batch, retaining the exact token request sent to CLOB."""
        if (not isinstance(tokens, (list, tuple)) or len(tokens) not in (2, 4, 6, 8)
                or not all(isinstance(t, str) and t.isascii() and t.isdecimal() for t in tokens)
                or len(set(tokens)) != len(tokens)):
            raise ValueError("expected one to four pairs of distinct native handicap token IDs")
        body = canonical([{"token_id": token} for token in tokens]).encode()
        return self._read("clob", subject, "/books", request_body=body, request_clock=request_clock)

    def _read(self, source, subject, path, *, params=None, request_body=None, request_clock=None):
        if not path.startswith("/") or path.startswith("//") or "?" in path:
            raise ValueError("expected a fixed API path")
        url = ORIGINS[source] + path
        if params:
            url += "?" + urlencode(params)
        start = iso((request_clock or self.clock)())
        headers = {
            "Accept": "application/json",
            "User-Agent": "polymarket861-football11/1",
            "Cache-Control": "no-cache",
        }
        method = "GET" if request_body is None else "POST"
        if request_body is not None:
            headers["Content-Type"] = "application/json"
        if source == "wiki_score":
            headers["User-Agent"] = "polymarket861-football11/1 (public match research; https://github.com/wmqfl861/polymarket861)"
        archive_request = request_body is not None or source == "wiki_score" or (source == "gamma" and path.startswith("/events/slug/"))
        request_headers = {k.lower(): v for k, v in headers.items()}
        response_headers = {}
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
                    method, url, headers=headers, content=request_body, follow_redirects=False
                ) as response:
                    status, date = response.status_code, response.headers.get("date")
                    age = response.headers.get("age")
                    if archive_request:
                        private = {"authorization", "proxy-authorization", "cookie", "set-cookie"}
                        request_headers = {k: v for k, v in response.request.headers.items() if k not in private}
                        response_headers = {k: v for k, v in response.headers.items() if k not in private}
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
                    if state == "ok" or archive_request:
                        buf = bytearray()
                        for chunk in response.iter_bytes():
                            if len(buf) + len(chunk) > MAX_BYTES:
                                state = "response_too_large"
                                break
                            buf.extend(chunk)
                        if state != "response_too_large":
                            body = bytes(buf)
                        if state == "ok":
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
            request_evidence=(method, request_headers, request_body, response_headers) if archive_request else None,
        )
        return Sample(rid, state, end, parsed, date, start, age, transport_error)
