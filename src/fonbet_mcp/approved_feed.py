"""Read-only, explicitly provider-authorized feed. Never bypasses access restrictions."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

LOG = logging.getLogger(__name__)
MAX_BYTES = 24 * 1024 * 1024


class FeedUnavailable(RuntimeError):
    """No verified current data."""


def _secure_url(url: str) -> str:
    p = urlsplit(url)
    if (p.scheme != "https" or not p.hostname or p.username or p.password or
            p.fragment or p.query or p.port not in (443, None)):
        raise ValueError("provider-approved URL must be HTTPS without credentials/query/fragment")
    return url


def _utc(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("provider as_of_utc missing")
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("provider timestamp timezone required")
    return t.astimezone(timezone.utc)


def _classify_html(body: bytes) -> str:
    # Only emit fixed categories. Never log HTML, headers other than media, or secrets.
    t = body[:64000].decode("utf-8", "ignore").casefold()
    if any(x in t for x in ("captcha", "verify you are human", "checking your browser", "challenge-platform")):
        return "challenge_indicated"
    if any(x in t for x in ("not available in your country", "not available in your region",
                            "недоступен в вашей стране", "недоступен в вашем регионе", "geo-restricted")):
        return "regional_restriction_indicated"
    if any(x in t for x in ("access denied", "request blocked", "forbidden", "доступ запрещен", "доступ запрещён")):
        return "access_denial_indicated"
    if any(x in t for x in ("maintenance", "service unavailable", "технические работы")):
        return "maintenance_indicated"
    return "html_unknown"


def _retry_after(response: httpx.Response) -> float:
    v = response.headers.get("retry-after", "")
    try:
        n = float(v)
    except ValueError:
        try:
            t = parsedate_to_datetime(v)
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            n = (t - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            n = 0
    return max(60.0, n) if math.isfinite(n) else 60.0


def validate_payload(payload: Any, event_id: int | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Full snapshot, not an incremental packet or empty/malformed HTML surrogate."""
    if not isinstance(payload, dict) or type(payload.get("packetVersion")) is not int:
        raise ValueError("packetVersion missing or invalid")
    if event_id is None and (type(payload.get("fromVersion")) is not int or payload["fromVersion"] != 0):
        raise ValueError("not a full snapshot")
    arrays = ("events", "sports", "customFactors") if event_id is None else ("events", "customFactors")
    for key in arrays:
        if not isinstance(payload.get(key), list) or not payload[key] or any(not isinstance(x, dict) for x in payload[key]):
            raise ValueError(f"{key} missing, empty or malformed")
    ev = payload["events"]
    ids = {x.get("id") for x in ev if type(x.get("id")) is int}
    if len(ids) != len(ev):
        raise ValueError("event ID missing or duplicated")
    if event_id is not None and event_id not in ids:
        raise ValueError("requested event ID absent")
    if event_id is None:
        sports = [x.get("id") for x in payload["sports"]]
        if any(type(x) is not int for x in sports) or len(set(sports)) != len(sports):
            raise ValueError("sport IDs invalid")
        sport_ids = set(sports)
        if any(x.get("sportId") not in sport_ids for x in ev):
            raise ValueError("event references absent sport")
        current = (now or datetime.now(timezone.utc)).timestamp()
        roots = {x["id"] for x in ev if x.get("place") == "line" and x.get("level") == 1 and
                 type(x.get("startTime")) is int and x["startTime"] > current}
        if not roots:
            raise ValueError("no future prematch root events")
    else:
        roots = {event_id}
    seen = set()
    good = 0
    for block in payload["customFactors"]:
        e = block.get("e")
        fs = block.get("factors")
        if type(e) is not int or e in seen or e not in ids or not isinstance(fs, list):
            raise ValueError("factor block malformed or duplicated")
        seen.add(e)
        if any(not isinstance(f, dict) or type(f.get("f")) is not int for f in fs):
            raise ValueError("factor malformed")
        for f in fs:
            v = f.get("v")
            if e in roots and type(v) in (float, int) and math.isfinite(v) and v > 1 and not f.get("b"):
                good += 1
    if not good:
        raise ValueError("no usable decimal odds")
    return payload


class ApprovedFeed:
    """Configured endpoint must be authorized by data provider. No discovery, mirrors or impersonation."""
    def __init__(self, *, url: str = "", approval_ref: str = "", event_url: str = "", token: str = "",
                 timeout: float = 20, min_interval: float = 60, max_age: float = 120,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = _secure_url(url) if url else ""
        self.event_url = _secure_url(event_url) if event_url else ""
        if self.event_url and (not self.url or urlsplit(self.event_url).hostname != urlsplit(self.url).hostname):
            raise ValueError("event URL must be a separately approved endpoint on the same origin")
        self.enabled = bool(self.url and approval_ref.strip())
        self.token = token
        self.timeout = max(1.0, min(float(timeout), 30.0))
        self.min_interval = max(60.0, float(min_interval))
        self.max_age = max(60.0, min(float(max_age), 900.0))
        if self.min_interval > self.max_age:
            raise ValueError("poll interval cannot exceed freshness limit")
        self.transport = transport
        self._lock = asyncio.Lock()
        self._latched = ""
        self._next_try = 0.0
        self._failures = 0
        self._cache: tuple[dict[str, Any], datetime, str, float] | None = None
        self._last_source_time: datetime | None = None
        self._last_source_hash: str | None = None
        self._last_error = "provider approval and feed URL required" if not self.enabled else "not fetched"

    @classmethod
    def from_env(cls, timeout: float = 20) -> ApprovedFeed:
        try:
            return cls(
                url=os.getenv("FONBET_APPROVED_FEED_URL", ""),
                approval_ref=os.getenv("FONBET_APPROVAL_REFERENCE", ""),
                event_url=os.getenv("FONBET_APPROVED_EVENT_URL", ""),
                token=os.getenv("FONBET_APPROVED_FEED_TOKEN", ""),
                timeout=timeout,
                min_interval=float(os.getenv("FONBET_APPROVED_MIN_INTERVAL", "60")),
                max_age=float(os.getenv("FONBET_APPROVED_MAX_AGE", "120")),
            )
        except (ValueError, TypeError):
            LOG.error("Provider feed configuration invalid; no requests enabled")
            client = cls(timeout=timeout)
            client._last_error = "provider feed configuration invalid"
            return client

    def _fresh(self, source: datetime) -> bool:
        age = (datetime.now(timezone.utc) - source).total_seconds()
        return -10 <= age <= self.max_age

    def health(self) -> dict[str, Any]:
        cache = self._cache
        fresh = bool(cache and self._fresh(cache[1]) and not self._latched and not self._last_error)
        return {
            "status": "fresh" if fresh else "not_ready",
            "source": "provider_approved_api" if self.enabled else "not_configured",
            "reason": "" if fresh else self._latched or self._last_error or "snapshot stale",
            "last_source_utc": self._last_source_time.isoformat() if self._last_source_time else None,
            "packet_version": cache[0]["packetVersion"] if fresh and cache else None,
            "event_count": len(cache[0]["events"]) if fresh and cache else None,
            "next_retry_seconds": max(0, math.ceil(self._next_try - time.monotonic())),
        }

    def _stop(self, reason: str) -> None:
        self._latched = reason
        self._last_error = reason
        self._cache = None
        LOG.warning("Authorized feed stopped: %s", reason)
        raise FeedUnavailable(reason)

    def _transient(self, reason: str, delay: float | None = None) -> None:
        self._failures += 1
        self._cache = None
        self._last_error = reason
        delay = max(self.min_interval, min(900.0, 60.0 * 2 ** min(self._failures - 1, 4)), delay or 0)
        self._next_try = time.monotonic() + delay
        LOG.warning("Authorized feed transient failure: %s; retry no earlier than %.0fs", reason, delay)
        raise FeedUnavailable(reason)

    async def current_line(self, lang: str = "ru") -> dict[str, Any]:
        return await self._fetch(event_id=None, lang=lang)

    async def event_view(self, event_id: int, lang: str = "ru") -> dict[str, Any]:
        if not self.event_url:
            raise FeedUnavailable("No separately approved full event-view feed")
        return await self._fetch(event_id=event_id, lang=lang)

    async def _fetch(self, event_id: int | None, lang: str) -> dict[str, Any]:
        # Source is an explicit single URL. No alternate host retries after any failure.
        if not self.enabled:
            raise FeedUnavailable("Provider-approved feed not configured; no external request sent")
        if lang != "ru":
            raise ValueError("configured feed contract supports ru only")
        acquired = False
        try:
            async with asyncio.timeout(self.timeout):
                async with self._lock:
                    acquired = True
                    if self._latched:
                        raise FeedUnavailable(self._latched)
                    now = time.monotonic()
                    cache = self._cache
                    if event_id is None and cache and self._fresh(cache[1]) and now < cache[3]:
                        return cache[0]
                    if now < self._next_try:
                        raise FeedUnavailable(self._last_error or "provider polling interval")
                    target = self.url if event_id is None else self.event_url
                    headers = {"Accept": "application/json"}
                    if self.token:
                        headers["Authorization"] = "Bearer " + self.token
                    params = {"lang": lang, "scopeMarket": "1600"}
                    if event_id is not None:
                        params["eventId"] = event_id
                    try:
                        async with httpx.AsyncClient(
                            timeout=httpx.Timeout(self.timeout, connect=min(5, self.timeout)),
                            transport=self.transport, follow_redirects=False, trust_env=False,
                        ) as c:
                            async with c.stream("GET", target, params=params, headers=headers) as r:
                                status = r.status_code
                                if 300 <= status < 500 and status != 429:
                                    self._stop(f"provider access not confirmed (HTTP {status})")
                                ct = r.headers.get("content-type", "").split(";")[0].strip().lower()
                                body = bytearray()
                                async for part in r.aiter_bytes():
                                    body.extend(part)
                                    if len(body) > MAX_BYTES:
                                        self._transient("response exceeds configured size limit")
                                prefix = bytes(body[:512]).lstrip().lower()
                                if "html" in ct or prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
                                    self._stop("provider HTML: " + _classify_html(bytes(body)))
                                if status == 429:
                                    self._transient("provider rate limited (429)", _retry_after(r))
                                if status == 503 and "retry-after" in r.headers:
                                    self._transient("provider unavailable (503)", _retry_after(r))
                                if status >= 500:
                                    self._transient(f"provider technical HTTP {status}")
                                if status != 200 or ct not in {"application/json", "application/vnd.fonbet+json"}:
                                    self._stop("provider response media/status unverified")
                    except httpx.TransportError as exc:
                        self._transient("provider transport failure: " + type(exc).__name__)
                    try:
                        envelope = json.loads(body)
                        if not isinstance(envelope, dict):
                            raise ValueError("envelope invalid")
                        source = _utc(envelope.get("as_of_utc"))
                        if not self._fresh(source):
                            raise ValueError("provider timestamp stale or in future")
                        data = validate_payload(envelope.get("payload"), event_id)
                        h = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                        if event_id is None and self._last_source_time:
                            if source < self._last_source_time:
                                raise ValueError("provider timestamp regressed")
                            if source == self._last_source_time and h != self._last_source_hash:
                                raise ValueError("same timestamp with changed payload")
                    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                        self._transient("invalid or stale provider payload: " + type(exc).__name__)
                    self._next_try = time.monotonic() + self.min_interval
                    self._failures = 0
                    self._last_error = ""
                    if event_id is None:
                        self._last_source_time, self._last_source_hash = source, h
                        self._cache = (data, source, h, self._next_try)
                    return data
        except TimeoutError:
            if acquired:
                self._transient("provider request deadline exhausted")
            raise FeedUnavailable("provider request queue deadline exhausted") from None
