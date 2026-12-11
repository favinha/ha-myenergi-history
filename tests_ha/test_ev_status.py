"""Read-only health, deadline boundaries and real sensor-platform lifecycle."""
import copy
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.myenergi_history as integration
from custom_components.myenergi_history.ev_status import EVStatusMonitor, latest_complete_day, snapshot
from custom_components.myenergi_history.octopus_ev import bounds

UTC=timezone.utc
NOW=datetime(2026,12,11,12,tzinfo=UTC)


def data(day=date(2026,12,10)):
    start,end=bounds(day)
    records={'123|'+(start+i*timedelta(minutes=30)).isoformat():{'consumption_kwh':0,'cost_gbp':0,'gbp_per_kwh':None}
             for i in range(int((end-start).total_seconds()/1800))}
    return {'energy':{'123|'+start.isoformat():4},'rates':{},'sessions':{},'manual_rates':{},
            'octopus_ev_records':records,'octopus_ev_downloads':{'status':'complete','last_success':(NOW-timedelta(hours=1)).isoformat(),'last_attempt':(NOW-timedelta(hours=1)).isoformat()}}


def test_fresh_status_has_only_safe_attributes():
    ledger=data();ledger['credentials']={'synthetic-secret':'never expose'}
    ledger['octopus_ev_downloads']['binding_sha256']='synthetic-private-account-marker'
    out=snapshot(ledger,{'enabled_since':NOW.isoformat(),'raw_error':'synthetic-private-error'},True,NOW)
    assert out['state']=='up_to_date' and out['latest_complete_day']=='2026-12-10'
    assert out['last_success']=='2026-12-11T11:00:00+00:00'
    assert not out['failed'] and not out['stale']
    assert all(value not in json.dumps(out) for value in ('synthetic-private','never expose','123|'))


@pytest.mark.parametrize('age,stale',[(1,False),(2,False),(3,False),(4,True)])
def test_supplier_lag_grace_uses_completed_uk_days(age,stale):
    out=snapshot(data(NOW.date()-timedelta(days=age)),{},True,NOW)
    assert out['stale']==stale and out['history_lag_days']==age


@pytest.mark.parametrize('hours,seconds,stale',[(24,0,False),(24,1,True),(25,0,True)])
def test_success_check_deadline_is_elapsed_time(hours,seconds,stale):
    ledger=data();ledger['octopus_ev_downloads']['last_success']=(NOW-timedelta(hours=hours,seconds=seconds)).isoformat()
    out=snapshot(ledger,{},True,NOW)
    assert out['stale']==stale
    if stale:assert out['state']=='stale' and '24 hours' in out['message']


def test_pending_supplier_is_distinct_from_failure_and_can_also_be_stale():
    ledger=data();ledger['octopus_ev_downloads']['status']='pending'
    assert snapshot(ledger,{},True,NOW)['state']=='waiting_for_supplier'
    ledger['octopus_ev_downloads']['last_success']=(NOW-timedelta(days=2)).isoformat()
    assert snapshot(ledger,{},True,NOW)['state']=='stale'


@pytest.mark.parametrize('status,reason',[('deferred','connection'),('failed','unsupported or invalid')])
def test_provider_errors_are_flagged_even_with_fresh_history(status,reason):
    ledger=data();ledger['octopus_ev_downloads']['status']=status
    out=snapshot(ledger,{},True,NOW)
    assert out['state']=='failed' and out['failed'] and not out['stale'] and reason in out['message']
    ledger['octopus_ev_downloads']['last_success']=(NOW-timedelta(days=2)).isoformat()
    assert snapshot(ledger,{},True,NOW)['failed'] and snapshot(ledger,{},True,NOW)['stale']


def test_disabled_keeps_coverage_without_a_false_failure():
    ledger=data();ledger['octopus_ev_downloads']['status']='deferred'
    out=snapshot(ledger,{'active_failure':'configuration'},False,NOW)
    assert out['state']=='disabled' and out['latest_complete_day']=='2026-12-10'
    assert not out['failed'] and not out['stale']


def test_first_download_grace_survives_no_data_and_future_success_does_not_hide_staleness():
    ledger={'energy':{},'octopus_ev_downloads':{}}
    assert snapshot(ledger,{'enabled_since':NOW.isoformat()},True,NOW)['state']=='waiting_for_supplier'
    assert snapshot(ledger,{'enabled_since':(NOW-timedelta(hours=25)).isoformat()},True,NOW)['state']=='stale'
    ledger=data();ledger['octopus_ev_downloads']['last_success']=(NOW+timedelta(days=3)).isoformat()
    assert snapshot(ledger,{'enabled_since':(NOW-timedelta(hours=25)).isoformat()},True,NOW)['stale']


@pytest.mark.parametrize('day', [date(2026,3,29),date(2026,10,25)])
def test_clock_change_days_require_all_46_or_50_intervals(day):
    ledger=data(day);assert latest_complete_day(ledger,NOW)==day
    ledger['octopus_ev_records'].pop(next(iter(ledger['octopus_ev_records'])))
    assert latest_complete_day(ledger,NOW) is None


def test_partial_latest_day_does_not_claim_complete_coverage_or_cross_chargers():
    ledger=data(date(2026,12,9));latest=data()['octopus_ev_records'];latest.pop(next(iter(latest)))
    ledger['octopus_ev_records'].update(latest)
    assert latest_complete_day(ledger,NOW)==date(2026,12,9)
    ledger['energy']['456|2026-12-10T00:00:00+00:00']=1
    assert latest_complete_day(ledger,NOW) is None


@pytest.mark.asyncio
async def test_configuration_failures_persist_separately_and_clear_without_price_writes(hass,freezer):
    freezer.move_to(NOW);store=Store(hass,1,'myenergi_history');original=data();await store.async_save(copy.deepcopy(original))
    mon=EVStatusMonitor(hass,'synthetic-status-entry',store,True);await mon.async_initialize()
    await mon.async_failure();assert (await mon.async_snapshot(NOW))['state']=='failed'
    restarted=EVStatusMonitor(hass,'synthetic-status-entry',store,True);await restarted.async_initialize()
    assert (await restarted.async_snapshot(NOW))['state']=='failed'
    assert restarted.health['enabled_since']==mon.health['enabled_since']
    await restarted.async_result();assert (await restarted.async_snapshot(NOW))['state']=='up_to_date'
    assert await store.async_load()==original


@pytest.mark.asyncio
async def test_status_storage_failure_is_visible_and_redacted(hass):
    store=Store(hass,1,'myenergi_history');mon=EVStatusMonitor(hass,'synthetic-status-entry',store,True)
    with patch.object(store,'async_load',side_effect=OSError('synthetic-secret-detail')):
        out=await mon.async_snapshot(NOW)
    assert out['state']=='failed' and out['failed'] and out['stale']
    assert 'synthetic-secret' not in json.dumps(out)


@pytest.mark.asyncio
async def test_real_sensor_registry_poll_and_reload_preserve_all_imported_data(hass,real_sensor_platform,freezer):
    freezer.move_to(NOW);original=data();store=Store(hass,1,'myenergi_history');await store.async_save(copy.deepcopy(original))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True});entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as statistics:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        registry=er.async_get(hass);unique=entry.entry_id+'_octopus_ev_history_status'
        entity_id=registry.async_get_entity_id('sensor','myenergi_history',unique)
        assert entity_id and hass.states.get(entity_id).state=='disabled'
        mon=hass.data[integration._SYNC_RUNTIME][entry.entry_id]['status_monitor'];mon.enabled=True
        await async_update_entity(hass,entity_id)
        assert hass.states.get(entity_id).state=='up_to_date'
        await mon.async_failure();await async_update_entity(hass,entity_id)
        assert hass.states.get(entity_id).state=='failed'
        await mon.async_result();freezer.move_to(NOW+timedelta(hours=25));await async_update_entity(hass,entity_id)
        assert hass.states.get(entity_id).state=='stale'
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert registry.async_get_entity_id('sensor','myenergi_history',unique)==entity_id
        assert await store.async_load()==original
        statistics.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(entity_id).state=='unavailable'


@pytest.mark.asyncio
async def test_automatic_configuration_failure_updates_health_without_changing_statistics(hass):
    original=data();store=Store(hass,1,'myenergi_history');await store.async_save(copy.deepcopy(original))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True,'automatic_octopus_ev_history':True});entry.add_to_hass(hass)
    with patch.object(integration,'async_add_external_statistics') as statistics:
        await integration.async_setup_entry(hass,entry)
        try:
            await hass.async_block_till_done(wait_background_tasks=True)
            mon=hass.data[integration._SYNC_RUNTIME][entry.entry_id]['status_monitor']
            assert (await mon.async_snapshot(datetime.now(UTC)))['failed']
            assert await store.async_load()==original
            statistics.assert_not_called()
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.parametrize('status,label',[('up_to_date','✅ Up to date'),('waiting_for_supplier','Waiting for supplier'),('stale','⚠️ Stale data'),('failed','🔴 Download failed'),('disabled','Automatic downloads disabled'),('unavailable','⚠️ Status unavailable')])
def test_dashboard_template_renders_each_health_state_without_actions(hass,status,label):
    from pathlib import Path
    import yaml
    from homeassistant.helpers.template import Template
    card=yaml.safe_load(Path('examples/octopus-ev-status-card.yaml').read_text())
    hass.states.async_set('sensor.octopus_ev_history_status',status,{'latest_complete_day':'2026-12-10','last_success':NOW.isoformat(),'last_attempt':NOW.isoformat(),'message':'Synthetic status message','failed':status=='failed','stale':status in ('failed','stale')})
    text=Template(card['content'],hass).async_render()
    assert label in text.replace('**','') and '## Octopus EV history' in text
    if status!='unavailable':assert '2026-12-10' in text
    if status=='failed':assert 'also overdue' in text
    assert card['type']=='markdown' and 'service' not in card
