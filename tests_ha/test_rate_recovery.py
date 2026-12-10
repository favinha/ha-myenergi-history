"""Regression checks for incomplete cost history and explicit zero corrections."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
import pytest
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.myenergi_history as integration

UTC=timezone.utc
START=datetime(2026,12,1,tzinfo=UTC)


def octopus(hass):
    entity='event.synthetic_previous_rates'
    hass.states.async_set(entity,'2026-12-10',{'mpan':'synthetic-meter-point','serial_number':'synthetic-meter','is_export':False})
    async def rates(product,tariff,smart,start,end):
        return [{'start':start+i*timedelta(minutes=30),'end':start+(i+1)*timedelta(minutes=30),'value_inc_vat':7,'is_capped':False} for i in range(int((end-start).total_seconds()/1800))]
    client=SimpleNamespace(async_get_electricity_rates=AsyncMock(side_effect=rates))
    account={'electricity_meter_points':[{'mpan':'synthetic-meter-point','meters':[{'serial_number':'synthetic-meter','is_export':False,'is_smart_meter':True}], 'agreements':[{'start':'2026-01-01T00:00:00Z','end':None,'product_code':'synthetic-product','tariff_code':'synthetic-tariff'}]}]}
    hass.data['octopus_energy']={'synthetic-account':{'CLIENT':client,'ACCOUNT':SimpleNamespace(account=account)}}
    return entity,client


@pytest.mark.asyncio
async def test_recover_missing_rates_publishes_cost_without_changing_energy(hass):
    entity,client=octopus(hass)
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'octopus_rate_entity':entity})
    entry.add_to_hass(hass)
    key='123|'+START.isoformat();store=Store(hass,1,'myenergi_history')
    await store.async_save({'energy':{key:4},'rates':{}})
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        await hass.services.async_call('myenergi_history','sync',{},blocking=True)
        assert not any(call.args[1]['unit_of_measurement']=='GBP' for call in add.call_args_list)
        result=await hass.services.async_call('myenergi_history','recover_rates',{},blocking=True,return_response=True)
        assert result['missing_rate_slots']==0
        assert (await store.async_load())['energy']=={key:4}
        costs=[call.args[2] for call in add.call_args_list if call.args[1]['unit_of_measurement']=='GBP']
        assert costs[-1][-1]['sum']==pytest.approx(.28)  # REST prices are pence, event prices GBP.
        count=client.async_get_electricity_rates.await_count
        await hass.services.async_call('myenergi_history','recover_rates',{},blocking=True,return_response=True)
        assert client.async_get_electricity_rates.await_count==count
        await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_explicit_cached_zero_correction_survives_csv_reimport(hass,tmp_path):
    folder=tmp_path/'myenergi_history';folder.mkdir()
    (folder/'myenergi-graph-energy-usage-synthetic.csv').write_text('Timestamp,My home-123 (kW)\n12/01/2026 00:00,0\n12/01/2026 01:00,2\n')
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True})
    entry.add_to_hass(hass)
    key='123|'+START.isoformat();other='123|'+(START+timedelta(hours=1)).isoformat()
    store=Store(hass,1,'myenergi_history');await store.async_save({'energy':{key:0,other:2},'rates':{}})
    cached={key:3.522,other:99}
    download=SimpleNamespace(async_cached=AsyncMock(return_value=(cached,{})),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=download),patch.object(integration,'async_add_external_statistics'):
        await integration.async_setup_entry(hass,entry)
        result=await hass.services.async_call('myenergi_history','correct_cached_zeros',{'hours':[START.isoformat()]},blocking=True,return_response=True)
        assert result['corrected_hours']==1
        await hass.services.async_call('myenergi_history','sync',{},blocking=True)
        assert (await store.async_load())['energy']=={key:3.522,other:2}
        replay=await hass.services.async_call('myenergi_history','correct_cached_zeros',{'hours':[START.isoformat()]},blocking=True,return_response=True)
        assert replay['corrected_hours']==0
        await integration.async_unload_entry(hass,entry)
        await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_recovery_bounds_preserves_known_prices_and_resumes(hass):
    from custom_components.myenergi_history.rate_recovery import RateRecovery
    entity,client=octopus(hass);recovery=RateRecovery(hass,entity,sleep=AsyncMock())
    energy={'123|'+(START-timedelta(days=75)+timedelta(days=i)).isoformat():1 for i in range(75)}
    first=min(key.split('|')[1] for key in energy);effective={first:.13};state={}
    for _ in range(5):
        fetched,result=await recovery.async_recover(energy,effective,state,datetime(2026,12,10,tzinfo=UTC))
        assert first not in fetched;effective.update(fetched)
        if result['status']=='complete':break
    assert result['missing_rate_slots']==0
    assert effective[first]==.13
    assert len(effective)>=150
    assert all(end-start<=timedelta(days=7) for _,_,_,start,end in [call.args for call in client.async_get_electricity_rates.call_args_list])
    assert client.async_get_electricity_rates.await_count>4


@pytest.mark.asyncio
async def test_recovery_failed_later_window_retains_success_and_backs_off(hass):
    from custom_components.myenergi_history.rate_recovery import RateRecovery
    entity,client=octopus(hass);real=client.async_get_electricity_rates.side_effect
    async def fail(product,tariff,smart,start,end):
        if start>=START+timedelta(days=7):raise RuntimeError('synthetic-private-detail')
        return await real(product,tariff,smart,start,end)
    client.async_get_electricity_rates.side_effect=fail
    energy={'123|'+START.isoformat():1,'123|'+(START+timedelta(days=8)).isoformat():1}
    recovery=RateRecovery(hass,entity,sleep=AsyncMock());state={};now=datetime(2026,12,10,tzinfo=UTC)
    fetched,result=await recovery.async_recover(energy,{},state,now)
    assert fetched and result['status']=='deferred' and result['missing_rate_slots']==2
    count=client.async_get_electricity_rates.await_count
    _,result=await recovery.async_recover(energy,fetched,state,now)
    assert result['status']=='retry_later' and client.async_get_electricity_rates.await_count==count
    assert not recovery.due(now) and recovery.due(now+timedelta(hours=1))


@pytest.mark.asyncio
async def test_wrong_meter_or_conflicting_agreements_do_not_fetch(hass):
    from custom_components.myenergi_history.rate_recovery import RateRecovery
    entity,client=octopus(hass);energy={'123|'+START.isoformat():1}
    hass.states.async_set(entity,'synthetic',{'mpan':'wrong','serial_number':'synthetic-meter'})
    recovery=RateRecovery(hass,entity,sleep=AsyncMock())
    fetched,result=await recovery.async_recover(energy,{}, {},datetime(2026,12,10,tzinfo=UTC))
    assert fetched=={} and result['status']=='deferred'
    client.async_get_electricity_rates.assert_not_awaited()
    entity,client=octopus(hass)
    agreements=hass.data['octopus_energy']['synthetic-account']['ACCOUNT'].account['electricity_meter_points'][0]['agreements']
    agreements.append({**agreements[0],'tariff_code':'conflicting-tariff'})
    fetched,result=await RateRecovery(hass,entity,sleep=AsyncMock()).async_recover(energy,{}, {},datetime(2026,12,10,tzinfo=UTC))
    assert fetched=={} and result['status']=='deferred';client.async_get_electricity_rates.assert_not_awaited()


def test_tariff_change_clips_windows_and_never_guesses_a_gap():
    from custom_components.myenergi_history.rate_recovery import agreement_windows
    change=START+timedelta(minutes=30)
    agreements=[{'start':START.isoformat(),'end':change.isoformat(),'product_code':'old','tariff_code':'old'}, {'start':(change+timedelta(minutes=30)).isoformat(),'end':None,'product_code':'new','tariff_code':'new'}]
    jobs=agreement_windows(agreements,{START,change,change+timedelta(minutes=30)})
    assert jobs==[('old','old',START,change),('new','new',change+timedelta(minutes=30),change+timedelta(minutes=60))]


@pytest.mark.parametrize('bad',[True,float('nan'),float('inf'),'invalid'])
def test_malformed_price_is_not_published(bad):
    from custom_components.myenergi_history.rate_recovery import normalize_rates
    with pytest.raises((ValueError,TypeError)):
        normalize_rates([{'start':START,'end':START+timedelta(minutes=30),'value_inc_vat':bad}],START,START+timedelta(hours=1))


def test_capped_prices_and_conflicting_duplicates_are_not_used():
    from custom_components.myenergi_history.rate_recovery import normalize_rates
    row={'start':START,'end':START+timedelta(minutes=30),'value_inc_vat':7}
    assert normalize_rates([{**row,'is_capped':True}],START,START+timedelta(hours=1))=={}
    assert normalize_rates([{**row,'value_inc_vat':-2}],START,START+timedelta(hours=1))=={START.isoformat():-.02}
    with pytest.raises(ValueError):normalize_rates([row,{**row,'value_inc_vat':8}],START,START+timedelta(hours=1))


@pytest.mark.asyncio
async def test_rate_only_startup_does_not_enable_portal_downloads(hass):
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'automatic_rate_recovery':True})
    entry.add_to_hass(hass)
    download=SimpleNamespace(async_due=AsyncMock(return_value=True),async_pull=AsyncMock(),async_cached=AsyncMock(return_value=({},{})),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=download):
        await integration.async_setup_entry(hass,entry)
        await hass.async_block_till_done(wait_background_tasks=True)
        download.async_pull.assert_not_awaited()
        await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_invalid_multi_hour_correction_saves_nothing(hass):
    from homeassistant.exceptions import HomeAssistantError
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True});entry.add_to_hass(hass)
    key='123|'+START.isoformat();other='123|'+(START+timedelta(hours=1)).isoformat()
    original={'energy':{key:0,other:2},'rates':{}};store=Store(hass,1,'myenergi_history');await store.async_save(original)
    download=SimpleNamespace(async_cached=AsyncMock(return_value=({key:3,other:4},{})),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=download),patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        try:
            with pytest.raises(HomeAssistantError):await hass.services.async_call('myenergi_history','correct_cached_zeros',{'hours':[START.isoformat(),(START+timedelta(hours=1)).isoformat()]},blocking=True,return_response=True)
            assert await store.async_load()==original
            add.assert_not_called()
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)
