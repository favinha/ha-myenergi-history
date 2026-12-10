import asyncio
import json
import os
import stat
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.myenergi_history.auth import PortalSession
from custom_components.myenergi_history.credentials import (
    REF, CredentialStorageError, async_replace_credentials, credential_store,
)
from custom_components.myenergi_history import ha_auth
from custom_components.myenergi_history.portal import CognitoTokens, PortalAuthError, COGNITO_ORIGIN

DOMAIN='myenergi_history'

@pytest.fixture(autouse=True)
async def close_runtime_after_test(hass):
    yield
    for runtime in list(hass.data.get(ha_auth._RUNTIME, {}).values()):
        await runtime.async_close()
    hass.data.pop(ha_auth._RUNTIME, None)

def tokens(expiry=None, refresh='synthetic-refresh'):
    return CognitoTokens('synthetic-id',refresh,expiry if expiry is not None else time.time()+3600)

async def test_private_disk_permissions_and_restart(hass):
    reference=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens()))
    store=credential_store(hass,reference)
    content=await hass.async_add_executor_job(store._path.read_text)
    assert 'synthetic-refresh' in content
    assert 'password' not in content and 'username' not in content
    if os.name=='posix':
        assert stat.S_IMODE((await hass.async_add_executor_job(store._path.stat)).st_mode)==0o600
    hass.data.pop('myenergi_history.credential_stores')
    subject,loaded=await credential_store(hass,reference).async_load()
    assert subject=='synthetic-sub'
    assert loaded==tokens(loaded.expires_at)

async def test_swallowed_save_error_cannot_be_reported_as_success(hass):
    reference=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens()))
    store=credential_store(hass,reference)
    with patch.object(store._store,'async_save',new_callable=AsyncMock):
        with pytest.raises(CredentialStorageError):
            await store.async_save('synthetic-sub',tokens(refresh='new-synthetic-refresh'))
    assert (await store.async_load())[1].refresh_token=='synthetic-refresh'

async def test_corrupt_file_is_redacted(hass):
    store=credential_store(hass,'a'*32)
    def write():
        store._path.parent.mkdir(parents=True,exist_ok=True)
        store._path.write_text('synthetic-private-broken-json')
    await hass.async_add_executor_job(write)
    with pytest.raises(CredentialStorageError) as error:
        await store.async_load()
    assert 'synthetic-private' not in str(error.value)

async def test_cancelled_write_finishes_before_cleanup(hass):
    store=credential_store(hass,'b'*32)
    started,release=asyncio.Event(),asyncio.Event()
    original=store._store.async_save
    async def slow(data):
        started.set();await release.wait();await original(data)
    with patch.object(store._store,'async_save',side_effect=slow):
        saving=asyncio.create_task(store.async_save('synthetic-sub',tokens()))
        await started.wait()
        saving.cancel()
        removal=asyncio.create_task(store.async_remove())
        await asyncio.sleep(0)
        assert not removal.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await saving
        await removal
    assert not store._path.exists()
    with pytest.raises(CredentialStorageError):
        await store.async_save('synthetic-sub',tokens())

async def test_clear_removes_tokens_but_preserves_private_account_binding(hass):
    ref=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens()))
    store=credential_store(hass,ref)
    await store.async_save('synthetic-sub',None)
    assert await store.async_load()==('synthetic-sub',None)
    content=await hass.async_add_executor_job(store._path.read_text)
    assert 'synthetic-refresh' not in content and 'synthetic-id' not in content

async def test_restart_renewal_is_durably_saved(hass,aioclient_mock):
    ref=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens(1)))
    entry=MockConfigEntry(domain=DOMAIN,data={REF:ref});entry.add_to_hass(hass)
    aioclient_mock.post(COGNITO_ORIGIN,headers={'content-type':'application/x-amz-json-1.1'},json={'AuthenticationResult':{
        'IdToken':'renewed-synthetic-id','RefreshToken':'rotated-synthetic-refresh',
        'ExpiresIn':3600,'TokenType':'Bearer'}})
    await ha_auth.async_setup_portal(hass,entry,ref)
    runtime=hass.data[ha_auth._RUNTIME][entry.entry_id]
    assert await runtime.async_get_id_token()=='renewed-synthetic-id'
    await ha_auth.async_unload_portal(hass,entry)
    assert runtime.session.closed
    assert runtime.provider._tokens is None
    subject,saved=await credential_store(hass,ref).async_load()
    assert saved.refresh_token=='rotated-synthetic-refresh'
    await ha_auth.async_setup_portal(hass,entry,ref)
    restored=hass.data[ha_auth._RUNTIME][entry.entry_id]
    assert await restored.async_get_id_token()=='renewed-synthetic-id'
    assert aioclient_mock.call_count==1
    await ha_auth.async_unload_portal(hass,entry)

async def test_revocation_starts_private_reauth_and_clears_saved_tokens(hass,aioclient_mock):
    ref=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens(1)))
    entry=MockConfigEntry(domain=DOMAIN,data={REF:ref});entry.add_to_hass(hass)
    aioclient_mock.post(COGNITO_ORIGIN,headers={'content-type':'application/x-amz-json-1.1'},status=400,json={'__type':'NotAuthorizedException'})
    await ha_auth.async_setup_portal(hass,entry,ref)
    with patch.object(entry,'async_start_reauth') as reauth:
        with pytest.raises(PortalAuthError):
            await hass.data[ha_auth._RUNTIME][entry.entry_id].async_get_id_token()
    reauth.assert_called_once_with(hass)
    assert await credential_store(hass,ref).async_load()==('synthetic-sub',None)
    await ha_auth.async_unload_portal(hass,entry)

async def test_removal_does_not_delete_ledger_and_late_saves_are_rejected(hass):
    ref=await async_replace_credentials(hass,PortalSession('synthetic-sub',tokens()))
    entry=MockConfigEntry(domain=DOMAIN,data={REF:ref});entry.add_to_hass(hass)
    ledger=Path(hass.config.path('.storage',DOMAIN))
    await hass.async_add_executor_job(ledger.write_text,'synthetic-ledger')
    await ha_auth.async_setup_portal(hass,entry,ref)
    await ha_auth.async_remove_portal(hass,entry)
    assert not credential_store(hass,ref)._path.exists()
    assert await hass.async_add_executor_job(ledger.read_text)=='synthetic-ledger'
    with pytest.raises(CredentialStorageError):
        await credential_store(hass,ref).async_save('synthetic-sub',tokens())

async def test_invalid_reference_cannot_select_an_arbitrary_file(hass):
    with pytest.raises(CredentialStorageError):
        credential_store(hass,'../../configuration.yaml')

async def test_csv_import_keeps_working_when_optional_credentials_are_corrupt(hass,hass_storage):
    import custom_components.myenergi_history as integration
    from custom_components.myenergi_history.core import UK
    ref='c'*32;private=credential_store(hass,ref)
    folder=Path(hass.config.path(DOMAIN))
    def write():
        private._path.parent.mkdir(parents=True,exist_ok=True)
        private._path.write_text('synthetic-corrupt-credentials')
        folder.mkdir()
        (folder/'myenergi-graph-energy-usage-synthetic.csv').write_text(
            'Timestamp,My home-123 (kW)\n1/1/2020 00:00,1\n')
    await hass.async_add_executor_job(write)
    entry=MockConfigEntry(domain=DOMAIN,data={'confirm_hourly_average':True,REF:ref})
    entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as add:
        assert await integration.async_setup_entry(hass,entry)
        await hass.services.async_call(DOMAIN,'sync',{},blocking=True)
        assert add.call_args_list[0].args[1]['statistic_id']=='myenergi_history:zappi_123_energy'
        assert len(hass_storage[DOMAIN]['data']['energy'])==1
        assert await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)
