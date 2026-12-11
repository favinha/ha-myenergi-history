"""Current-release HA storage/lifecycle smoke test, without the older HA harness."""
import tempfile
import time
import unittest
from unittest.mock import patch
from aiohttp.resolver import ThreadedResolver
from pathlib import Path

from homeassistant.core import HomeAssistant
from custom_components.myenergi_history.auth import PortalSession
from custom_components.myenergi_history.config_flow import ConfigFlow, OptionsFlow, login_schema, schema
from custom_components.myenergi_history.credentials import async_replace_credentials, credential_store, REF
from custom_components.myenergi_history.ha_auth import async_setup_portal, async_unload_portal
from custom_components.myenergi_history.portal import CognitoTokens


class OfflineResolver(ThreadedResolver):
    real_close = ThreadedResolver.close


class CurrentHaStorage(unittest.IsolatedAsyncioTestCase):
    async def test_private_roundtrip_runtime_and_disconnect(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            hass=HomeAssistant(folder)
            try:
                session=PortalSession('synthetic-sub',CognitoTokens('synthetic-id','synthetic-refresh',time.time()+3600))
                reference=await async_replace_credentials(hass,session)
                private=credential_store(hass,reference)
                self.assertEqual(await private.async_load(),('synthetic-sub',session.tokens))
                self.assertEqual(schema({})({'confirm_hourly_average':False,'allow_adjusted_rates':False})['connect_portal'],False)
                login=login_schema()({'username':'synthetic@example.test','password':'synthetic-password'})
                self.assertEqual(login['password'],'synthetic-password')
                entry=SimpleNamespace(entry_id='synthetic-entry',async_start_reauth=lambda h: self.fail('unexpected reauth'))
                # A full HA boot initializes network/zeroconf. This isolated
                # smoke test uses a resolver that never opens a network socket.
                with patch("homeassistant.helpers.aiohttp_client._async_make_resolver", return_value=OfflineResolver()):
                    await async_setup_portal(hass,entry,reference)
                runtime=hass.data['myenergi_history.portal_runtime'][entry.entry_id]
                self.assertEqual(await runtime.async_get_id_token(),'synthetic-id')
                await async_unload_portal(hass,entry)
                self.assertTrue(runtime.session.closed)
                self.assertIsNone(runtime.provider._tokens)
                await private.async_remove()
                self.assertFalse(private._path.exists())
            finally:
                await hass.async_stop(force=True)


if __name__=='__main__':
    unittest.main()

class CurrentHaStartup(unittest.IsolatedAsyncioTestCase):
    async def test_fired_startup_listener_can_unload_without_removing_twice(self):
        import logging
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
        import custom_components.myenergi_history as integration
        with tempfile.TemporaryDirectory() as folder:
            hass=HomeAssistant(folder)
            hass.config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock(),async_unload_platforms=AsyncMock(return_value=True))
            cleanup=[]
            entry=SimpleNamespace(entry_id='synthetic-entry',data={'confirm_hourly_average':True,'automatic_downloads':True},options={},async_on_unload=cleanup.append)
            entry.async_create_background_task=lambda h,coro,name:h.async_create_background_task(coro,name)
            downloads=SimpleNamespace(async_due=AsyncMock(return_value=False),async_close=AsyncMock())
            try:
                with patch('homeassistant.config_entries.ConfigEntries.async_forward_entry_setups',new_callable=AsyncMock),patch('homeassistant.config_entries.ConfigEntries.async_unload_platforms',new_callable=AsyncMock,return_value=True),patch.object(integration,'HistoryDownloads',return_value=downloads),patch('homeassistant.helpers.event.async_track_time_interval',return_value=lambda:None),patch('homeassistant.helpers.event.async_track_utc_time_change',return_value=lambda:None):
                    await integration.async_setup_entry(hass,entry)
                    with self.assertNoLogs('homeassistant.core',logging.ERROR):
                        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
                        await hass.async_block_till_done(wait_background_tasks=True)
                        self.assertEqual(downloads.async_due.await_count,1)
                        await integration.async_unload_entry(hass,entry)
                        for cancel in cleanup:cancel()
            finally:await hass.async_stop(force=True)
