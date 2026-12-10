"""Private token storage, separate from config entries and the energy ledger."""
import asyncio
import json
import re
import uuid
from dataclasses import asdict
from pathlib import Path

from homeassistant.helpers.storage import Store

from .auth import PortalSession
from .portal import CognitoTokens, PortalError

REF = "portal_credential_id"
_REGISTRY = "myenergi_history.credential_stores"


class CredentialStorageError(PortalError):
    """A redacted local credential-storage failure."""


def credential_store(hass, reference):
    if not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{32}", reference):
        raise CredentialStorageError("Invalid private credential reference")
    stores = hass.data.setdefault(_REGISTRY, {})
    if reference not in stores:
        stores[reference] = CredentialStore(hass, reference)
    return stores[reference]


class CredentialStore:
    def __init__(self, hass, reference):
        self.hass = hass
        self.key = "myenergi_history.auth." + reference
        self._path = Path(hass.config.path(".storage", self.key))
        self._store = Store(hass, 1, self.key, private=True, atomic_writes=True)
        self._lock = asyncio.Lock()
        self._retired = False

    def _read(self):
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if document["version"] != 1 or document["key"] != self.key:
                raise ValueError
            return document["data"]
        except FileNotFoundError:
            return None

    async def async_load(self):
        async with self._lock:
            try:
                data = await self.hass.async_add_executor_job(self._read)
                if data is None:
                    return None, None
                if not isinstance(data.get("subject"), str) or not data["subject"]:
                    raise ValueError
                raw = data["tokens"]
                tokens = CognitoTokens(**raw) if raw is not None else None
                return data["subject"], tokens
            except Exception:
                raise CredentialStorageError("Unable to read private portal credentials") from None

    async def async_save(self, subject, tokens):
        async with self._lock:
            if self._retired:
                raise CredentialStorageError("Private portal connection was replaced or removed")
            if not isinstance(subject, str) or not subject or (tokens is not None and not isinstance(tokens, CognitoTokens)):
                raise CredentialStorageError("Invalid private portal credentials")
            data = {"subject": subject, "tokens": asdict(tokens) if tokens is not None else None}
            try:
                task = self.hass.async_create_task(self._store.async_save(data), "Save private portal session")
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    # An executor write cannot be stopped by cancellation. Keep
                    # the lock until it finishes before cleanup/removal proceeds.
                    await task
                    raise
                # Released HA versions log/swallow write errors. A fresh disk
                # read, not Store's in-memory cache, must confirm persistence.
                if await self.hass.async_add_executor_job(self._read) != data:
                    raise OSError
            except Exception:
                raise CredentialStorageError("Unable to save private portal credentials") from None

    async def async_remove(self):
        async with self._lock:
            try:
                await self._store.async_remove()
                if await self.hass.async_add_executor_job(self._path.exists):
                    raise OSError
            except Exception:
                raise CredentialStorageError("Unable to remove private portal credentials") from None
            self._retired = True  # Late callbacks cannot recreate disconnected credentials.


async def async_replace_credentials(hass, session: PortalSession, previous=None):
    reference = uuid.uuid4().hex
    store = credential_store(hass, reference)
    try:
        await store.async_save(session.subject, session.tokens)
        if previous:
            await credential_store(hass, previous).async_remove()
    except BaseException:
        # Best effort cleanup of a newly created file; never delete the ledger.
        try:
            await store.async_remove()
        except CredentialStorageError:
            pass
        raise
    return reference
