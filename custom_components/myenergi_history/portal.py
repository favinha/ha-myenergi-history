"""Experimental read-only portal transport; not enabled by the HA config flow.

Authentication is supplied by a renewable ID-token provider. This module never
reads browser storage, accepts passwords, or persists tokens or response bodies.
"""
import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Protocol

from aiohttp import ClientError, ClientSession, ClientTimeout

ORIGIN = "https://myaccount.myenergi.com"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class PortalError(Exception):
    """Safe to display: contains neither request parameters nor response bodies."""


class PortalAuthError(PortalError):
    """Renewable sign-in is required."""


class PortalRateLimitError(PortalError):
    """Stop this sync; do not hammer an undocumented endpoint."""


class IdTokenProvider(Protocol):
    async def async_get_id_token(self, *, force_refresh: bool = False) -> str:
        """Return a current Cognito ID token, or renew it when explicitly asked.

        Implementations must protect refresh credentials, coalesce concurrent
        renewals, and raise a redacted exception when private sign-in is needed.
        """


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An offset-aware datetime is required")
    return value.astimezone(timezone.utc)


class PortalClient:
    """Only the two observed history operations are exposed.

    Reuse a caller-owned aiohttp session, preferably with a DummyCookieJar and
    no tracing/default authentication. Do not log the session's request data.
    """

    def __init__(self, session: ClientSession, tokens: IdTokenProvider):
        self._session = session
        self._tokens = tokens
        self._lock = asyncio.Lock()

    async def _request(self, method, path, **kwargs):
        # Serialize requests and bound authentication retries to one per call.
        async with self._lock:
            for attempt in range(2):
                try:
                    token = await self._tokens.async_get_id_token(force_refresh=bool(attempt))
                    if not isinstance(token, str) or not token or re.search(r"\s", token):
                        raise ValueError
                except Exception:
                    raise PortalAuthError("Portal sign-in or renewal required") from None
                try:
                    async with self._session.request(
                        method, ORIGIN + path,
                        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                        timeout=ClientTimeout(total=30), allow_redirects=False,
                        raise_for_status=False, **kwargs,
                    ) as response:
                        if response.status == 401:
                            if attempt == 0:
                                continue
                            raise PortalAuthError("Portal sign-in or renewal required")
                        if response.status == 403:
                            raise PortalAuthError("Portal history access denied")
                        if response.status == 429:
                            raise PortalRateLimitError("Portal rate limit reached; sync stopped")
                        if response.status != 200:
                            raise PortalError(f"Portal history request failed (HTTP {response.status})")
                        if response.content_type != "application/json":
                            raise PortalError("Unexpected portal response type")
                        body = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            body.extend(chunk)
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise PortalError("Portal history response is too large")
                        try:
                            return json.loads(body)
                        except (ValueError, UnicodeError):
                            raise PortalError("Invalid portal JSON response") from None
                except (ClientError, TimeoutError):
                    raise PortalError("Portal history connection failed") from None

    async def async_download_charge_logs(self, serial: str, start: datetime, end: datetime):
        """Return decoded CSV for one charger and explicit UTC range.

        Date endpoint inclusivity is not yet verified; callers must overlap
        windows and apply the existing completed-session cutoff after parsing.
        """
        start, end = _utc(start), _utc(end)
        if start >= end:
            raise ValueError("History start must precede end")
        if not isinstance(serial, str) or not re.fullmatch(r"[0-9]+", serial):
            raise ValueError("A numeric charger serial is required")
        result = await self._request("GET", "/api/ChargeLogs/DownloadData", params={
            "zappiSerials": serial, "dateFormat": "M/d/yyyy",
            "fromDate": start.isoformat().replace("+00:00", "Z"),
            "toDate": end.isoformat().replace("+00:00", "Z"),
            "timezone": "Europe/London",
        })
        if not isinstance(result, str):
            raise PortalError("Expected a JSON string containing charging CSV")
        return result

    async def async_hourly_raw(self, hub_id: str, day: datetime):
        """Fetch one UTC day; return device groups without guessing device IDs.

        A UTC day is exactly 24 hours. UK local days across DST require separate
        UTC coverage and filtering; no local-midnight conversion is implied.
        """
        day = _utc(day)
        if any((day.hour, day.minute, day.second, day.microsecond)):
            raise ValueError("Hourly requests require UTC midnight")
        if not isinstance(hub_id, str) or not hub_id.strip():
            raise ValueError("A hub ID is required")
        result = await self._request("POST", "/api/Graphs/DevicesOfHubDataHourly", json={
            "hubId": hub_id, "dayTimestampsUtc": [int(day.timestamp() * 1000)], "duration": 24,
        })
        if not isinstance(result, dict) or result.get("status") is not True:
            raise PortalError("Portal hourly export was unsuccessful")
        groups = result.get("content")
        if not isinstance(groups, dict) or any(
            not isinstance(key, str) or not isinstance(rows, list)
            or any(not isinstance(row, dict) for row in rows)
            for key, rows in groups.items()
        ):
            raise PortalError("Unexpected portal hourly device groups")
        return groups
