"""Restart checkpoints, failure isolation and HA action/schedule checks."""
import asyncio
import copy
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.myenergi_history.downloads import HistoryDownloads,DownloadStore
from custom_components.myenergi_history.history import HistoryHub
from custom_components.myenergi_history.portal import PortalError,PortalRateLimitError,PortalAuthError

UTC=timezone.utc
NOW=datetime(2026,12,10,12,tzinfo=UTC)
HEADER='Zappi Serial,Plugged Date,Plugged Time,Unplugged Date,Unplugged Time,Charge Start Date,Charge Start Time,Charge Stop Date,Charge Stop Time,Charge Delivered (kWh),Green Energy Delivered (kWh)\n'

class MemoryStore:
    def __init__(self):self.data=None
    async def load(self):return copy.deepcopy(self.data)
    async def save(self,data):self.data=copy.deepcopy(data)

class Client:
    def __init__(self):self.days=[];self.failure=None;self.logs=[];self.gaps=False
    async def async_history_hubs(self):return (HistoryHub('synthetic-hub',('123',)),)
    async def async_hourly_raw(self,hub,day):
        self.days.append(day)
        if self.failure and len(self.days)>1:raise self.failure
        rows=[dict(yr=day.year,mon=day.month,dom=day.day,hr=h,h1b=3600000) for h in range(24)]
        if self.gaps:rows[1]['nd']=True;rows.pop(2)
        return {'U123':rows}
    async def async_download_charge_logs(self,serial,start,end):
        self.logs.append((start,end))
        return HEADER

def manager(hass,*,store=None,client=None,subject='synthetic-account'):
    client=client or Client()
    runtime=SimpleNamespace(subject=subject,client=client)
    return HistoryDownloads(hass,runtime,store=store or MemoryStore(),sleep=AsyncMock()),client

@pytest.mark.asyncio
async def test_initial_batch_restart_and_rolling_idempotence(hass):
    store=MemoryStore();download,client=manager(hass,store=store)
    first=await download.async_pull(NOW)
    assert first['status']=='pending' and first['processed_days']==7
    assert client.days[0]==datetime(2026,9,10,tzinfo=UTC)
    assert len(store.data['energy'])==145
    resumed,_=manager(hass,store=store,client=client)
    while (await resumed.async_pull(NOW))['status']=='pending':
        pass
    assert client.days[7]==datetime(2026,9,17,tzinfo=UTC)
    assert len(store.data['energy'])==2161
    before=copy.deepcopy(store.data['energy'])
    result=await resumed.async_pull(NOW)
    assert result['status']=='complete'
    assert store.data['energy']==before
    assert len(client.days)==98
    assert not await resumed.async_due(NOW)
    assert await resumed.async_due(NOW+timedelta(days=1))
    assert not await resumed.async_due(NOW+timedelta(days=1),pending_only=True)

@pytest.mark.asyncio
async def test_day_failure_keeps_previous_checkpoint_and_retries_failed_day(hass):
    download,client=manager(hass);client.failure=PortalError('safe failure')
    with pytest.raises(PortalError):await download.async_pull(NOW)
    checkpoint=download.store.data['hubs']['synthetic-hub']['next_day']
    assert checkpoint=='2026-09-11T00:00:00+00:00'
    assert len(download.store.data['energy'])==1
    count=len(client.days)
    assert (await download.async_pull(NOW))['status']=='retry_later'
    assert len(client.days)==count
    assert not await download.async_due(NOW+timedelta(minutes=59))
    client.failure=None
    await download.async_pull(NOW+timedelta(hours=1),max_days=1)
    assert client.days[-1].isoformat()==checkpoint
    assert len(download.store.data['energy'])==25

@pytest.mark.asyncio
async def test_rate_limit_uses_six_hour_backoff(hass):
    download,client=manager(hass);client.failure=PortalRateLimitError('safe rate limit')
    with pytest.raises(PortalRateLimitError):await download.async_pull(NOW)
    assert download.store.data['retry_after']==NOW.timestamp()+21600
    assert not await download.async_due(NOW+timedelta(hours=5))
    assert await download.async_due(NOW+timedelta(hours=6))

@pytest.mark.asyncio
async def test_no_zero_fill_and_wrong_serial_does_not_advance(hass):
    download,client=manager(hass);client.gaps=True
    result=await download.async_pull(NOW,max_days=2)
    assert result['gap_observations']==2
    assert len(download.store.data['energy'])==23
    client.async_download_charge_logs=AsyncMock(return_value=HEADER+'999,9/12/2026,00:00,9/12/2026,01:00,9/12/2026,00:00,9/12/2026,01:00,1,0\n')
    before=copy.deepcopy(download.store.data)
    with pytest.raises(PortalError):await download.async_pull(NOW,max_days=1)
    assert download.store.data['energy']==before['energy']
    assert download.store.data['hubs']['synthetic-hub']['next_day']==before['hubs']['synthetic-hub']['next_day']

@pytest.mark.asyncio
async def test_account_binding_full_backfill_and_no_devices(hass):
    store=MemoryStore();download,_=manager(hass,store=store)
    await download.async_pull(NOW,max_days=1)
    other,client=manager(hass,store=store,subject='synthetic-other-account')
    assert await other.async_cached()==({}, {})
    await other.async_pull(NOW,max_days=1)
    assert store.data['account']=='synthetic-other-account'
    first=client.days[-1]
    await other.async_pull(NOW,full_backfill=True,max_days=1)
    assert client.days[-1]==first
    client.async_history_hubs=AsyncMock(return_value=())
    with pytest.raises(PortalError):await other.async_pull(NOW)

@pytest.mark.asyncio
async def test_cancellation_and_concurrent_call_do_not_duplicate_or_write_late(hass):
    download,client=manager(hass)
    entered,release=asyncio.Event(),asyncio.Event()
    async def sleep(_):entered.set();await release.wait()
    download.sleep=sleep
    task=asyncio.create_task(download.async_pull(NOW))
    await entered.wait()
    assert (await download.async_pull(NOW))['status']=='busy'
    closing=asyncio.create_task(download.async_close())
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):await task
    await closing
    assert not client.days
    assert download.store.data is None

@pytest.mark.asyncio
async def test_private_checkpoint_actual_disk_and_swallowed_failure(hass):
    download,_=manager(hass,store=DownloadStore(hass))
    await download.async_pull(NOW,max_days=1)
    import stat
    assert stat.S_IMODE(download.store.path.stat().st_mode)==0o600
    restored,_=manager(hass,store=DownloadStore(hass))
    assert len((await restored.async_cached())[0])==1
    with patch.object(restored.store.store,'async_save',new_callable=AsyncMock):
        with pytest.raises(PortalError):await restored.async_pull(NOW,max_days=1)
    restored.store.path.write_text('synthetic-broken-cache')
    with pytest.raises(PortalError) as error:await restored.async_cached()
    assert 'synthetic-broken' not in str(error.value)

@pytest.mark.asyncio
async def test_service_import_preserves_manual_energy_and_replay(hass):
    import custom_components.myenergi_history as integration
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True})
    entry.add_to_hass(hass)
    client=Client();runtime=SimpleNamespace(subject='synthetic-account',client=client,async_close=AsyncMock())
    existing='123|2026-12-07T00:00:00+00:00'
    ledger=Store(hass,1,'myenergi_history')
    await ledger.async_save({'energy':{existing:4},'rates':{}})
    async def setup(*args):hass.data.setdefault('myenergi_history.portal_runtime',{})[entry.entry_id]=runtime
    with patch.object(integration,'async_setup_portal',side_effect=setup),patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        download=hass.data[integration._SYNC_RUNTIME][entry.entry_id]['downloads']
        download.sleep=AsyncMock()
        with patch.object(integration,'datetime') as dt:
            dt.now.return_value=NOW;dt.combine=datetime.combine
            result=await hass.services.async_call('myenergi_history','download_history',{},blocking=True,return_response=True)
            assert result['processed_days']==7
            partial=add.call_args_list[-1].args[2]
            assert next(row['sum'] for row in partial if row['start']==datetime(2026,12,6,23,tzinfo=UTC))==145
            assert all(a['sum']<=b['sum'] for a,b in zip(partial,partial[1:]))
            while (await download.async_pull(NOW))['status']=='pending':
                pass
            await hass.services.async_call('myenergi_history','sync',{},blocking=True)
            old=copy.deepcopy((await ledger.async_load())['energy'])
            await hass.services.async_call('myenergi_history','download_history',{},blocking=True,return_response=True)
            assert (await ledger.async_load())['energy']==old
        saved=await ledger.async_load()
        assert saved['energy'][existing]==4
        assert existing not in saved['portal_energy_keys']
        assert add.call_args_list[-1].args[1]['statistic_id']=='myenergi_history:zappi_123_energy'
        assert add.call_args_list[-1].args[2][-1]['sum']==2164
        late_sync=hass.data[integration._SYNC_RUNTIME][entry.entry_id]['sync']
        count=add.call_count
        await integration.async_unload_entry(hass,entry)
        await late_sync()
        assert add.call_count==count
        await entry._async_process_on_unload(hass)

@pytest.mark.asyncio
async def test_disconnected_download_fails_safely_but_csv_import_survives(hass,tmp_path):
    import custom_components.myenergi_history as integration
    folder=tmp_path/'myenergi_history';folder.mkdir()
    (folder/'myenergi-graph-energy-usage-synthetic.csv').write_text('Timestamp,My home-123 (kW)\n1/1/2020 00:00,2\n')
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'automatic_downloads':True})
    entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        with pytest.raises(HomeAssistantError):await hass.services.async_call('myenergi_history','download_history',{},blocking=True,return_response=True)
        assert add.call_args.args[2][-1]['sum']==2
        await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)

@pytest.mark.asyncio
async def test_startup_recovery_daily_schedule_and_rates_do_not_hammer_portal(hass):
    import custom_components.myenergi_history as integration
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'automatic_downloads':True,'octopus_rate_entity':'event.synthetic_rates'})
    entry.add_to_hass(hass)
    download=SimpleNamespace(async_due=AsyncMock(return_value=True),async_pull=AsyncMock(return_value={'status':'complete'}),async_cached=AsyncMock(return_value=({},{})),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=download),patch('homeassistant.helpers.event.async_track_time_interval',return_value=lambda:None) as interval,patch('homeassistant.helpers.event.async_track_utc_time_change',return_value=lambda:None) as hourly:
        await integration.async_setup_entry(hass,entry)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert download.async_pull.await_count==1
        assert download.async_due.call_args.kwargs=={'pending_only':False}
        assert interval.call_args.args[2]==timedelta(minutes=15)
        await interval.call_args.args[1](NOW)
        assert download.async_due.call_args.kwargs=={'pending_only':True}
        count=download.async_pull.await_count
        callback=hourly.call_args.args[1]
        await callback(datetime(2026,3,29,7,tzinfo=UTC))  # 08:00 BST
        await callback(datetime(2026,3,29,8,tzinfo=UTC))  # 09:00 BST
        await callback(datetime(2026,10,26,8,tzinfo=UTC)) # 08:00 GMT
        assert download.async_pull.await_count==count+2
        count=download.async_pull.await_count
        hass.states.async_set('event.synthetic_rates','synthetic',{'rates':[{'start':'2026-01-01T00:00:00Z','end':'2026-01-01T00:30:00Z','value_inc_vat':.1}]})
        await hass.async_block_till_done()
        assert download.async_pull.await_count==count
        await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)

@pytest.mark.asyncio
async def test_transport_discovery_and_expired_session_renewal_are_connected(hass,aioclient_mock):
    from custom_components.myenergi_history.credentials import async_replace_credentials
    from custom_components.myenergi_history.auth import PortalSession
    from custom_components.myenergi_history.portal import CognitoTokens,ORIGIN,COGNITO_ORIGIN
    from custom_components.myenergi_history.ha_auth import async_setup_portal,async_unload_portal
    from custom_components.myenergi_history.credentials import credential_store
    reference=await async_replace_credentials(hass,PortalSession('synthetic-account',CognitoTokens('synthetic-id','synthetic-refresh',1)))
    entry=MockConfigEntry(domain='myenergi_history',data={})
    entry.add_to_hass(hass)
    product={'status':True,'content':{'hubs':[{'hub':{'id':'synthetic-hub'},'deviceIds':['synthetic-device']}],'devices':[{'device':{'id':'synthetic-device','deviceType':'zappi','serialNumber':'123'}}]}}
    aioclient_mock.post(COGNITO_ORIGIN,headers={'content-type':'application/x-amz-json-1.1'},json={'AuthenticationResult':{'IdToken':'renewed-synthetic-id','RefreshToken':'rotated-synthetic-refresh','ExpiresIn':3600,'TokenType':'Bearer'}})
    aioclient_mock.get(ORIGIN+'/api/Product/UserHubsAndDevices',headers={'content-type':'application/json'},json=product)
    aioclient_mock.post(ORIGIN+'/api/Graphs/DevicesOfHubDataHourly',headers={'content-type':'application/json'},json={'status':True,'content':{'U123':[dict(yr=2026,mon=9,dom=10,hr=23,h1b=3600000)]}})
    aioclient_mock.get(ORIGIN+'/api/ChargeLogs/DownloadData',headers={'content-type':'application/json'},json=HEADER)
    await async_setup_portal(hass,entry,reference)
    runtime=hass.data['myenergi_history.portal_runtime'][entry.entry_id]
    try:
        download=HistoryDownloads(hass,runtime,store=DownloadStore(hass),sleep=AsyncMock())
        result=await download.async_pull(NOW,max_days=1)
        assert result['downloaded_hours']==1
        assert (await credential_store(hass,reference).async_load())[1].refresh_token=='rotated-synthetic-refresh'
        assert aioclient_mock.call_count==4
        assert (await download.async_cached())[0]=={'123|2026-09-10T23:00:00+00:00':1.0}
    finally:await async_unload_portal(hass,entry)

@pytest.mark.asyncio
async def test_cold_start_callback_runs_on_home_assistant_loop(hass):
    import custom_components.myenergi_history as integration
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from unittest.mock import PropertyMock
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'automatic_downloads':True})
    entry.add_to_hass(hass)
    download=SimpleNamespace(async_due=AsyncMock(return_value=True),async_pull=AsyncMock(return_value={'status':'complete'}),async_cached=AsyncMock(return_value=({},{})),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=download):
        with patch.object(type(hass),'is_running',new_callable=PropertyMock,return_value=False):
            await integration.async_setup_entry(hass,entry)
        assert download.async_pull.await_count==0
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert download.async_pull.await_count==1
        await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)

@pytest.mark.asyncio
async def test_discovery_failure_before_a_new_daily_job_still_gets_retried(hass):
    download,client=manager(hass)
    download.store.data={'account':'synthetic-account','energy':{},'sessions':{},'active_hubs':['synthetic-hub'],'hubs':{'synthetic-hub':{'serials':['123'],'last_success':'2026-12-09T00:00:00+00:00','gaps':{}}},'retry_after':0}
    client.async_history_hubs=AsyncMock(side_effect=PortalError('safe discovery failure'))
    with pytest.raises(PortalError):await download.async_pull(NOW)
    assert (await download.async_pull(NOW))['retry_in_seconds']==3600
    assert not await download.async_due(NOW+timedelta(minutes=59),pending_only=True)
    assert await download.async_due(NOW+timedelta(hours=1),pending_only=True)
