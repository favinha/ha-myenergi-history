"""Experimental read-only portal transport; not enabled by the HA config flow.

Authentication is supplied by a renewable ID-token provider. This module never
reads browser storage or accepts passwords. Optional credential persistence is
delegated to a private application-owned callback; response bodies are not logged.
"""
import asyncio
import json
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from aiohttp import ClientError, ClientSession, ClientTimeout

ORIGIN = "https://myaccount.myenergi.com"
COGNITO_ORIGIN = "https://cognito-idp.eu-west-2.amazonaws.com/"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_AUTH_RESPONSE_BYTES = 64 * 1024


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


def _secret(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_+=./-]+", value))


@dataclass(frozen=True)
class CognitoTokens:
    """Private credentials from a future sign-in flow, never from chat/browser extraction.

    expires_at is an absolute Unix timestamp, supplied by that flow. No access
    token is retained because the portal uses the ID token. repr hides all fields.
    """

    id_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: float = field(repr=False)
    device_key: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if (not _secret(self.id_token) or not _secret(self.refresh_token)
                or type(self.expires_at) not in (int, float)
                or not math.isfinite(self.expires_at)
                or (self.device_key is not None and not _secret(self.device_key))):
            raise ValueError("Invalid private portal session")


async def _json_body(response, *, limit, content_types):
    if response.content_type not in content_types:
        raise PortalError("Unexpected portal response type")
    body = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        body.extend(chunk)
        if len(body) > limit:
            raise PortalError("Portal response is too large")
    try:
        return json.loads(body)
    except (ValueError, UnicodeError):
        raise PortalError("Invalid portal JSON response") from None


class CognitoTokenProvider:
    """Renew a privately authorized session using the observed Cognito operation.

    There is no initial login or HA storage/config-flow connection here. The
    caller owns a session without default authentication, tracing or cookies.
    async_store, when supplied, atomically stores CognitoTokens or clears them
    on None. It must never log its input. Without it, credentials stay in memory.
    """

    def __init__(self, session: ClientSession, client_id: str, tokens: CognitoTokens,
                 *, async_store=None, clock=time.time):
        if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_+]{1,128}", client_id):
            raise ValueError("Invalid public Cognito client ID")
        if not isinstance(tokens, CognitoTokens):
            raise ValueError("A private portal session is required")
        self._session = session
        self._client_id = client_id
        self._tokens = tokens
        self._async_store = async_store
        self._clock = clock
        self._lock = asyncio.Lock()
        self._generation = 0
        self._needs_store = False

    async def _store(self):
        if self._needs_store:
            if self._async_store is not None:
                try:
                    await self._async_store(self._tokens)
                except Exception:
                    raise PortalError("Unable to save private portal session") from None
            self._needs_store = False

    async def _invalidate(self):
        self._tokens = None
        self._generation += 1
        self._needs_store = True
        await self._store()
        raise PortalAuthError("Private portal sign-in required")

    async def async_forget(self):
        """Drop this runtime's credentials without removing persisted sign-in."""
        async with self._lock:
            self._tokens = None
            self._generation += 1
            self._needs_store = False

    async def async_get_id_token(self, *, force_refresh=False):
        observed_generation = self._generation
        async with self._lock:
            pending_store = self._needs_store
            # A rotated token is never submitted again just because saving it
            # failed. Retry the private save first, including after cancellation.
            await self._store()
            tokens = self._tokens
            if tokens is None:
                raise PortalAuthError("Private portal sign-in required")
            forced = force_refresh and observed_generation == self._generation and not pending_store
            if not forced and self._clock() + 30 < tokens.expires_at:
                return tokens.id_token
            started = self._clock()
            payload = {"ClientId": self._client_id, "RefreshToken": tokens.refresh_token}
            if tokens.device_key is not None:
                payload["DeviceKey"] = tokens.device_key
            try:
                async with self._session.post(
                    COGNITO_ORIGIN, json=payload, allow_redirects=False,
                    raise_for_status=False, timeout=ClientTimeout(total=30),
                    headers={"Content-Type": "application/x-amz-json-1.1",
                             "X-Amz-Target": "AWSCognitoIdentityProviderService.GetTokensFromRefreshToken"},
                ) as response:
                    if response.status in (401, 403):
                        await self._invalidate()
                    if response.status == 429:
                        raise PortalRateLimitError("Portal renewal rate limit reached")
                    if response.status not in (200, 400):
                        raise PortalError(f"Portal renewal failed (HTTP {response.status})")
                    result = await _json_body(response, limit=MAX_AUTH_RESPONSE_BYTES,
                                              content_types={"application/json", "application/x-amz-json-1.1"})
                    if response.status == 400:
                        error_type = result.get("__type", "") if isinstance(result, dict) else ""
                        error_type = error_type.rsplit("#", 1)[-1] if isinstance(error_type, str) else ""
                        if error_type in {"NotAuthorizedException", "UserNotFoundException",
                                          "TokenRevokedException", "RefreshTokenReuseException"}:
                            await self._invalidate()
                        if error_type == "TooManyRequestsException":
                            raise PortalRateLimitError("Portal renewal rate limit reached")
                        raise PortalError("Portal renewal was rejected")
            except (ClientError, TimeoutError):
                raise PortalError("Portal renewal connection failed") from None
            auth = result.get("AuthenticationResult") if isinstance(result, dict) else None
            if not isinstance(auth, dict):
                raise PortalError("Invalid portal renewal result")
            ttl = auth.get("ExpiresIn")
            if (auth.get("TokenType") != "Bearer" or type(ttl) not in (int, float)
                    or not math.isfinite(ttl) or ttl <= 0 or not math.isfinite(started + ttl)):
                raise PortalError("Invalid portal renewal result")
            try:
                renewed = CognitoTokens(auth.get("IdToken"), auth.get("RefreshToken", tokens.refresh_token),
                                        started + ttl, tokens.device_key)
            except ValueError:
                raise PortalError("Invalid portal renewal result") from None
            self._tokens = renewed
            self._generation += 1
            self._needs_store = True
            await self._store()
            return renewed.id_token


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
                    if not _secret(token):
                        raise ValueError
                except PortalError:
                    raise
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
                        return await _json_body(response, limit=MAX_RESPONSE_BYTES,
                                                content_types={"application/json"})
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

    async def async_history_hubs(self):
        """Read owned hub/device membership; retain only history selectors."""
        from .history import parse_products
        result = await self._request('GET', '/api/Product/UserHubsAndDevices')
        return parse_products(result)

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
