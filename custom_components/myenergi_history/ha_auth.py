"""Home Assistant lifecycle for an optional private portal session."""
import logging

from aiohttp import DummyCookieJar
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .auth import CLIENT_ID
from .credentials import REF, CredentialStorageError, credential_store
from .portal import CognitoTokenProvider, PortalAuthError, PortalClient

_LOGGER = logging.getLogger(__name__)
_RUNTIME = "myenergi_history.portal_runtime"


class PortalRuntime:
    def __init__(self, hass, entry, subject, tokens, store):
        self.hass, self.entry = hass, entry
        self.subject = subject  # Private cache binding; never a diagnostic value.
        self.session = async_create_clientsession(hass, auto_cleanup=False,
                                                   cookie_jar=DummyCookieJar(), trust_env=False)

        async def save(value):
            await store.async_save(subject, value)

        self.provider = CognitoTokenProvider(self.session, CLIENT_ID, tokens, async_store=save)
        self.client = PortalClient(self.session, self)

    async def async_get_id_token(self, *, force_refresh=False):
        try:
            return await self.provider.async_get_id_token(force_refresh=force_refresh)
        except PortalAuthError:
            self.entry.async_start_reauth(self.hass)
            raise

    async def async_close(self):
        await self.provider.async_forget()
        # This is a dedicated session on an HA-owned shared connector. The HA
        # helper requires detach(), leaving connector shutdown to Home Assistant.
        self.session.detach()


async def async_setup_portal(hass, entry, reference):
    if not reference:
        return
    try:
        store = credential_store(hass, reference)
        subject, tokens = await store.async_load()
        if subject is None or tokens is None:
            entry.async_start_reauth(hass)
            return
    except CredentialStorageError:
        # Optional portal problems must not disable working CSV/statistics imports.
        _LOGGER.warning("Private portal credentials unavailable; CSV imports remain active")
        return
    hass.data.setdefault(_RUNTIME, {})[entry.entry_id] = PortalRuntime(hass, entry, subject, tokens, store)


async def async_unload_portal(hass, entry):
    runtime = hass.data.get(_RUNTIME, {}).pop(entry.entry_id, None)
    if runtime is not None:
        await runtime.async_close()


async def async_remove_portal(hass, entry):
    await async_unload_portal(hass, entry)
    # Options can supersede the original reference. Remove either private file,
    # tolerating an already-removed initial connection, never the energy ledger.
    for reference in {entry.data.get(REF), entry.options.get(REF)} - {None}:
        await credential_store(hass, reference).async_remove()
