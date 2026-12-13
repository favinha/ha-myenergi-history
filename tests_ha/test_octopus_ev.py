"""Automatic EV history: strict source validation, scoped auth client and cost-only writes."""
import asyncio
import copy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.myenergi_history as integration
from custom_components.myenergi_history.octopus_ev import (
    EVHistoryDownloads, EVHistoryError, QUERY, STATE, bounds, next_day, normalize,
)

UTC = timezone.utc
DAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 11, 9, tzinfo=UTC)
POINT = 'synthetic-import-point'
ENTITY = 'event.synthetic_previous_rates'


def response(day=DAY, price=6.6):
    start, end = bounds(day)
    edges = []
    for i in range(int((end-start)/timedelta(minutes=30))):
        at = start + i*timedelta(minutes=30)
        stats = [{'label': label, 'type': 'CONSUMPTION_COST', 'value': str(energy),
                  'costInclTax': {'costCurrency': 'GBP', 'estimatedAmount': str(energy*rate), 'pricePerUnit': {'amount': str(rate)}}}
                 for label,energy,rate in [('EV Low Rate', 2 if i == 0 else 0, price), ('EV Standard Rate', 0, 36)]]
        edges.append({'node': {'__typename': 'IntervalMeasurementType', 'unit': 'kwh', 'startAt': at.isoformat(),
                      'endAt': (at+timedelta(minutes=30)).isoformat(), 'durationInSeconds': 1800,
                      'metaData': {'statistics': stats}}})
    return {'data': {'account': {'properties': [{'id': 'synthetic-property', 'electricityMeterPoints': [{'mpan': POINT}],
            'measurements': {'edges': edges, 'pageInfo': {'hasNextPage': False}},
            'modelledMeasurements': {'edges': [], 'pageInfo': {'hasNextPage': False}}}]}}}


def prop(r):return r['data']['account']['properties'][0]
def node(r):return prop(r)['measurements']['edges'][0]['node']


def ledger():
    at=bounds(DAY)[0]
    return {'energy': {'123|'+at.isoformat(): 4}, 'rates': {(at+i*timedelta(minutes=30)).isoformat(): .36 for i in range(2)},
            'manual_rates': {}, 'sessions': {'synthetic-session': {'kwh': 4}}, 'energy_corrections': {'synthetic-zero': 3.522}}


def connect(hass, result=None):
    hass.states.async_set(ENTITY,'2026-12-11',{'mpan':POINT,'serial_number':'synthetic-meter','is_export':False})
    client=SimpleNamespace(async_get_electricity_rates=AsyncMock(), async_run_graphql_query=AsyncMock(return_value=result or response()))
    account={'id':'synthetic-account','electricity_meter_points':[{'mpan':POINT,'meters':[{'serial_number':'synthetic-meter','is_export':False}], 'agreements':[]}]}
    hass.data['octopus_energy']={'synthetic-account':{'CLIENT':client,'ACCOUNT':SimpleNamespace(account=account)}}
    return client


@pytest.mark.parametrize('day,count',[(DAY,48),(date(2026,3,29),46),(date(2026,10,25),50)])
def test_complete_uk_days_and_dst(day,count):
    records,digest=normalize(response(day),POINT,day)
    assert len(records)==count and len(digest)==64
    assert sum(v['cost_gbp'] for v in records.values())==pytest.approx(.132)
    assert sum(v['gbp_per_kwh'] is not None for v in records.values())==1


@pytest.mark.parametrize('fault',['gap','pagination','modelled_pagination','currency','unit','arithmetic','nan','boolean','timezone','duration','duplicate_EV','missing_EV','duplicate','wrong_point','errors','modelled_invalid'])
def test_invalid_or_partial_source_never_becomes_a_discount(fault):
    r=response();p=prop(r);n=node(r);s=n['metaData']['statistics'][0]
    if fault=='gap':p['measurements']['edges'].pop()
    elif fault=='pagination':p['measurements']['pageInfo']['hasNextPage']=True
    elif fault=='modelled_pagination':p['modelledMeasurements']['pageInfo']['hasNextPage']=True
    elif fault=='currency':s['costInclTax']['costCurrency']='EUR'
    elif fault=='unit':n['unit']='wh'
    elif fault=='arithmetic':s['costInclTax']['estimatedAmount']='999'
    elif fault=='nan':s['value']='NaN'
    elif fault=='boolean':s['value']=True
    elif fault=='timezone':n['startAt']='2026-12-08T00:00:00'
    elif fault=='duration':n['durationInSeconds']=3600
    elif fault=='duplicate_EV':n['metaData']['statistics'].append(copy.deepcopy(s))
    elif fault=='missing_EV':n['metaData']['statistics'].pop()
    elif fault=='duplicate':
        x=copy.deepcopy(p['measurements']['edges'][0]);x['node']['unit']='wh';p['measurements']['edges'].append(x)
    elif fault=='wrong_point':p['electricityMeterPoints']=[{'mpan':'other-meter'}]
    elif fault=='errors':r['errors']=[{'message':'synthetic-private-message'}]
    elif fault=='modelled_invalid':
        x=copy.deepcopy(p['measurements']['edges'][0]);x['node']['unit']='wh';p['modelledMeasurements']['edges']=[x]
    with pytest.raises(EVHistoryError) as error:normalize(r,POINT,DAY)
    assert 'synthetic-private-message' not in str(error.value)


def test_modelled_statistics_are_authoritative_and_free_charging_is_valid():
    r=response(price=36);x=copy.deepcopy(prop(r)['measurements']['edges'][0])
    x['node']['metaData']['statistics'][0]['costInclTax'].update(estimatedAmount='0',pricePerUnit={'amount':'0'})
    prop(r)['modelledMeasurements']['edges']=[x]
    records,_=normalize(r,POINT,DAY)
    assert records[bounds(DAY)[0].isoformat()]['gbp_per_kwh']==0
    assert records[bounds(DAY)[0].isoformat()]['consumption_kwh']==2


@pytest.mark.parametrize('modelled',[False,True])
@pytest.mark.parametrize('off_peak_price,expected_energy,expected_cost,expected_price',[
    ('6',1,.06,.06), ('0',3,1.08,.36), ('-2',1,-.02,-.02),
])
def test_mixed_ev_allocations_follow_verified_supplier_csv_selection(
        modelled,off_peak_price,expected_energy,expected_cost,expected_price):
    # Synthetic equivalent of the real failure: two independently valid EV
    # allocations in one half-hour. The supplier CSV prefers a nonzero off-peak
    # cost, otherwise a nonzero peak cost. It does not export their weighted sum.
    r=response();n=node(r)
    n['metaData']['statistics']=[
        {'label':'EV Low Rate','type':'CONSUMPTION_COST','value':'1',
         'costInclTax':{'costCurrency':'GBP','estimatedAmount':off_peak_price,
                       'pricePerUnit':{'amount':off_peak_price}}},
        {'label':'EV Standard Rate','type':'CONSUMPTION_COST','value':'3',
         'costInclTax':{'costCurrency':'GBP','estimatedAmount':'108',
                       'pricePerUnit':{'amount':'36'}}},
    ]
    if modelled:
        prop(r)['modelledMeasurements']['edges']=[copy.deepcopy(prop(r)['measurements']['edges'][0])]
        n['metaData']['statistics']=response()['data']['account']['properties'][0]['measurements']['edges'][0]['node']['metaData']['statistics']
    records,_=normalize(r,POINT,DAY)
    assert records[bounds(DAY)[0].isoformat()]=={
        'consumption_kwh':expected_energy,'cost_gbp':expected_cost,'gbp_per_kwh':expected_price}


@pytest.mark.parametrize('fault',['currency','arithmetic','unit_price','negative_energy'])
def test_unselected_peak_allocation_is_still_validated(fault):
    r=response();p=node(r)['metaData']['statistics'][1]
    p.update(value='1',costInclTax={'costCurrency':'GBP','estimatedAmount':'36','pricePerUnit':{'amount':'36'}})
    if fault=='currency':p['costInclTax']['costCurrency']='EUR'
    elif fault=='arithmetic':p['costInclTax']['estimatedAmount']='999'
    elif fault=='unit_price':p['costInclTax']['pricePerUnit']['amount']='NaN'
    else:p['value']='-1'
    with pytest.raises(EVHistoryError):normalize(r,POINT,DAY)


def test_two_positive_zero_cost_allocations_remain_ambiguous():
    r=response()
    for item in node(r)['metaData']['statistics']:
        item.update(value='1',costInclTax={'costCurrency':'GBP','estimatedAmount':'0','pricePerUnit':{'amount':'0'}})
    with pytest.raises(EVHistoryError):normalize(r,POINT,DAY)


@pytest.mark.asyncio
async def test_client_query_is_fixed_read_only_scoped_and_restart_throttled(hass):
    client=connect(hass);original=ledger();mgr=EVHistoryDownloads(hass,ENTITY)
    saved,report=await mgr.async_prepare(original,NOW,day=DAY)
    assert report['source_half_hours']==48 and report['changed_records']==48
    assert all(saved[k]==v for k,v in original.items())
    assert saved['octopus_ev_imports'][report['source_sha256']]['source']=='octopus_home_ev_query_estimate'
    query,variables=client.async_run_graphql_query.call_args.args
    assert query==QUERY and 'mutation' not in query.lower()
    assert variables['utilityFilters'][0]['electricityFilters']['marketSupplyPointId']==POINT
    assert variables['startAt']=='2026-12-07T12:00:00+00:00'
    assert client.async_run_graphql_query.call_args.kwargs=={'target':'kraken'}
    _,later=await EVHistoryDownloads(hass,ENTITY).async_prepare(saved,NOW+timedelta(seconds=30),day=DAY)
    assert later['status']=='retry_later' and client.async_run_graphql_query.await_count==1


@pytest.mark.asyncio
async def test_cached_preview_and_repeat_are_idempotent_but_revisions_replace_prices(hass):
    client=connect(hass);mgr=EVHistoryDownloads(hass,ENTITY);original=ledger()
    preview,first=await mgr.async_prepare(original,NOW,day=DAY)
    applied,_=await mgr.async_prepare(original,NOW,day=DAY)
    assert preview==applied and client.async_run_graphql_query.await_count==1
    replay,result=await mgr.async_prepare(applied,NOW+timedelta(seconds=1),day=DAY)
    assert result['changed_records']==0
    client.async_run_graphql_query.return_value=response(price=36)
    revised,result=await mgr.async_prepare(replay,NOW+timedelta(minutes=6),day=DAY)
    assert result['changed_records']==48
    assert revised['energy']==original['energy'] and revised['manual_rates']==original['manual_rates']
    assert next(iter(revised['octopus_ev_records'].values()))['gbp_per_kwh']==.36


@pytest.mark.asyncio
async def test_missing_days_and_errors_preserve_prices_and_backoff(hass):
    client=connect(hass);mgr=EVHistoryDownloads(hass,ENTITY);saved,_=await mgr.async_prepare(ledger(),NOW,day=DAY)
    p=response();prop(p)['measurements']['edges'].pop();client.async_run_graphql_query.return_value=p
    pending,report=await mgr.async_prepare(saved,NOW+timedelta(minutes=6),day=DAY)
    assert report['status']=='pending' and pending['octopus_ev_records']==saved['octopus_ev_records']
    client.async_run_graphql_query.side_effect=RuntimeError('synthetic-secret-should-not-escape')
    deferred,report=await mgr.async_prepare(pending,NOW+timedelta(minutes=12),day=DAY)
    assert report['status']=='deferred' and 'synthetic-secret' not in str(report)
    assert deferred['octopus_ev_records']==saved['octopus_ev_records']
    _,report=await EVHistoryDownloads(hass,ENTITY).async_prepare(deferred,NOW+timedelta(minutes=13),day=DAY)
    assert report['status']=='retry_later'


@pytest.mark.asyncio
@pytest.mark.parametrize('status,revision,age,retries',[
    ('failed',None,120,True), ('failed',None,30,False),
    ('deferred',None,120,False), ('failed','csv_mixed_ev_v1',120,False),
])
async def test_parser_upgrade_retries_old_validation_failure_once_with_minute_spacing(
        hass,status,revision,age,retries):
    client=connect(hass);original=ledger()
    original[STATE]={'status':status,'last_attempt':(NOW-timedelta(seconds=age)).isoformat(),
                     'retry_after':NOW.timestamp()+3600}
    if revision:original[STATE]['normalizer_revision']=revision
    saved,report=await EVHistoryDownloads(hass,ENTITY).async_prepare(original,NOW,day=DAY)
    assert client.async_run_graphql_query.await_count==int(retries)
    if retries:
        assert report['status']=='downloaded' and saved[STATE]['normalizer_revision']=='csv_mixed_ev_v1'
        # A new validation failure is not repeatedly exempted from its backoff.
        saved[STATE].update(status='failed',retry_after=NOW.timestamp()+3600)
        _,again=await EVHistoryDownloads(hass,ENTITY).async_prepare(saved,NOW+timedelta(minutes=2),day=DAY)
        assert again['status']=='retry_later' and client.async_run_graphql_query.await_count==1
    else:
        assert report['status']=='retry_later' and saved==original


@pytest.mark.asyncio
async def test_wrong_or_changed_meter_multiple_chargers_and_future_day_are_rejected(hass):
    client=connect(hass);mgr=EVHistoryDownloads(hass,ENTITY);saved,_=await mgr.async_prepare(ledger(),NOW,day=DAY)
    hass.data['octopus_energy']['synthetic-account']['ACCOUNT'].account['id']='different-account'
    with pytest.raises(EVHistoryError,match='meter changed'):await mgr.async_prepare(saved,NOW,day=DAY)
    connect(hass);many=ledger();many['energy']['456|'+bounds(DAY)[0].isoformat()]=4
    with pytest.raises(EVHistoryError,match='one cached charger'):await mgr.async_prepare(many,NOW,day=DAY)
    with pytest.raises(EVHistoryError,match='completed UK day'):await mgr.async_prepare(ledger(),NOW,day=NOW.date())


@pytest.mark.asyncio
async def test_unload_cancels_inflight_source_without_mutating_the_ledger(hass):
    client=connect(hass);started=asyncio.Event()
    async def slow(*args,**kwargs):started.set();await asyncio.Event().wait()
    client.async_run_graphql_query.side_effect=slow;mgr=EVHistoryDownloads(hass,ENTITY);original=ledger()
    task=asyncio.create_task(mgr.async_prepare(original,NOW,day=DAY));await started.wait();await mgr.async_close()
    assert task.cancelled() and original==ledger()


def test_day_rotation_revisits_recent_history_and_does_not_invent_missing_days():
    saved=ledger();assert next_day(saved,NOW)==date(2026,12,10)
    saved[STATE]={'days':{'2026-12-10':{'retry_after':NOW.timestamp()+3600}}}
    assert next_day(saved,NOW)==date(2026,12,9)
    saved[STATE]['days']['2026-12-09']={'retry_after':NOW.timestamp()+3600}
    assert next_day(saved,NOW)==DAY


@pytest.mark.asyncio
async def test_public_action_preview_cost_only_apply_replay_and_reload(hass,freezer):
    freezer.move_to(NOW)
    connect(hass);original=ledger();store=Store(hass,1,'myenergi_history');await store.async_save(copy.deepcopy(original))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True,'octopus_rate_entity':ENTITY});entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        async def run(**kw):return await hass.services.async_call('myenergi_history','download_octopus_ev_history',{'day':DAY.isoformat(),**kw},blocking=True,return_response=True)
        try:
            preview=await run();assert preview['status']=='preview'
            assert await store.async_load()==original;add.assert_not_called()
            with pytest.raises(HomeAssistantError,match='Confirm this Octopus'):await run(apply=True)
            applied=await run(apply=True,confirm_same_account=True)
            assert applied['status']=='applied' and applied['published_cost_series']==2
            saved=await store.async_load();assert all(saved[k]==v for k,v in original.items())
            assert all(c.args[1]['unit_of_measurement']=='GBP' for c in add.call_args_list)
            # Only the first half-hour has positive source EV consumption.
            assert applied['new_zappi_estimated_cost_gbp']==pytest.approx(.852)
            count=add.call_count;replay=await run(apply=True,confirm_same_account=True)
            assert replay['status']=='no_change' and add.call_count==count
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)
            await integration.async_setup_entry(hass,entry)
            replay=await run(apply=True,confirm_same_account=True)
            assert replay['status'] in ('retry_later','no_change') and add.call_count==count
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_mixed_allocation_recovery_preserves_existing_csv_prices_and_statistics(hass,freezer):
    freezer.move_to(NOW)
    client=connect(hass);manager=EVHistoryDownloads(hass,ENTITY)
    original,_=await manager.async_prepare(ledger(),NOW-timedelta(hours=2),day=DAY)
    original[STATE].update(status='failed',retry_after=NOW.timestamp()-1)
    # Same CSV-selected allocation, with a newly present peak allocation. The
    # rejected response must recover without repricing previously imported CSV.
    mixed=response();node(mixed)['metaData']['statistics'][1].update(
        value='1',costInclTax={'costCurrency':'GBP','estimatedAmount':'36','pricePerUnit':{'amount':'36'}})
    client.async_run_graphql_query.return_value=mixed
    store=Store(hass,1,'myenergi_history');await store.async_save(copy.deepcopy(original))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,
          'allow_adjusted_rates':True,'octopus_rate_entity':ENTITY});entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as publish:
        await integration.async_setup_entry(hass,entry)
        try:
            runtime=hass.data[integration._SYNC_RUNTIME][entry.entry_id]
            monitor=runtime['status_monitor'];monitor.enabled=True
            assert (await monitor.async_snapshot(NOW))['failed']
            preview=await hass.services.async_call('myenergi_history','download_octopus_ev_history',
                {'day':DAY.isoformat()},blocking=True,return_response=True)
            assert preview['status']=='no_change' and preview['source_half_hours']==48
            assert await store.async_load()==original
            result=await hass.services.async_call('myenergi_history','download_octopus_ev_history',
                {'day':DAY.isoformat(),'apply':True,'confirm_same_account':True},blocking=True,return_response=True)
            assert result['status']=='no_change' and result['published_cost_series']==0
            saved=await Store(hass,1,'myenergi_history').async_load()
            assert saved[STATE]['status']=='complete'
            assert all(saved[k]==v for k,v in original.items() if k!=STATE)
            assert not (await monitor.async_snapshot(NOW))['failed']
            publish.assert_not_called()
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_automatic_startup_and_timer_do_not_enable_myenergi_downloads(hass,freezer):
    freezer.move_to(NOW)
    clock=datetime.now(UTC);today=clock.date();client=connect(hass,response(today-timedelta(days=1)))
    original=ledger();store=Store(hass,1,'myenergi_history');await store.async_save(copy.deepcopy(original))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True,
          'octopus_rate_entity':ENTITY,'automatic_octopus_ev_history':True});entry.add_to_hass(hass)
    portal=SimpleNamespace(async_cached=AsyncMock(return_value=({},{})),async_pull=AsyncMock(),async_close=AsyncMock())
    with patch.object(integration,'HistoryDownloads',return_value=portal),patch.object(integration,'async_add_external_statistics') as add,patch('homeassistant.helpers.event.async_track_time_interval',return_value=lambda:None) as timer:
        await integration.async_setup_entry(hass,entry)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            assert client.async_run_graphql_query.await_count==1
            assert (await store.async_load())['energy']==original['energy']
            portal.async_pull.assert_not_awaited()
            assert all(c.args[1]['unit_of_measurement']=='GBP' for c in add.call_args_list)
            scheduled=timer.call_args.args[1];assert timer.call_args.args[2]==timedelta(minutes=15)
            later=clock+timedelta(minutes=15)
            class Clock(datetime):
                @classmethod
                def now(cls,tz=None):return later.astimezone(tz) if tz else later.replace(tzinfo=None)
            client.async_run_graphql_query.return_value=response(today-timedelta(days=2))
            with patch.object(integration,'datetime',Clock):await scheduled(later)
            assert client.async_run_graphql_query.await_count==2
            assert (await store.async_load())['energy']==original['energy']
            portal.async_pull.assert_not_awaited()
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_options_require_the_import_meter_and_estimate_consent(hass,no_setup):
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True});entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    result=await hass.config_entries.options.async_configure(result['flow_id'],user_input={
        'confirm_hourly_average':True,'allow_adjusted_rates':False,'automatic_octopus_ev_history':True,
        'portal_action':'keep','usage_csv_timezone':'UTC'})
    assert result['errors']=={'base':'confirm_octopus_ev'}


@pytest.mark.asyncio
async def test_malformed_source_is_a_failure_not_a_normal_supplier_delay(hass):
    from custom_components.myenergi_history.ev_status import snapshot
    bad=response();node=prop(bad)['measurements']['edges'][0]['node'];node['unit']='wh'
    connect(hass,bad);original=ledger();candidate,report=await EVHistoryDownloads(hass,ENTITY).async_prepare(original,NOW,day=DAY)
    assert report['status']=='failed' and candidate[STATE]['status']=='failed'
    assert 'octopus_ev_records' not in candidate and candidate['energy']==original['energy']
    assert snapshot(candidate,{'enabled_since':NOW.isoformat()},True,NOW)['state']=='failed'
