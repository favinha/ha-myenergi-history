from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
import copy
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.helpers import entity_registry as er
from homeassistant.exceptions import HomeAssistantError
from homeassistant.core import State
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.myenergi_history as integration
from custom_components.myenergi_history.intelligent import retained_observations

UTC = timezone.utc
START = datetime(2026, 12, 8, 13, tzinfo=UTC)
KEY = START.isoformat()
EVIDENCE = {KEY: {'gbp_per_kwh': .066, 'observed_at': (START + timedelta(hours=1)).isoformat(), 'source_kind': 'current_day_rates'}}


@pytest.mark.asyncio
async def test_preview_apply_replay_and_sync_preserve_energy_and_evidence(hass):
    entry = MockConfigEntry(domain='myenergi_history', data={'confirm_hourly_average': True, 'allow_adjusted_rates': True})
    entry.add_to_hass(hass)
    original = {'energy': {'123|' + KEY: 4}, 'rates': {KEY: .36, (START + timedelta(minutes=30)).isoformat(): .36},
                'manual_rates': {}, 'sessions': {}, 'manual_energy_corrections': {}}
    store = Store(hass, 1, 'myenergi_history'); await store.async_save(copy.deepcopy(original))
    report = {'conflicting_slots': 0, 'forecast_only_slots': 1}
    with patch.object(integration, 'retained_observations', AsyncMock(return_value=(EVIDENCE, report))), patch.object(integration, 'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass, entry)
        preview = await hass.services.async_call('myenergi_history', 'recover_intelligent_rates', {}, blocking=True, return_response=True)
        assert preview['status'] == 'preview' and preview['estimated_saving_gbp'] == pytest.approx(.588)
        assert await store.async_load() == original
        add.assert_not_called()
        applied = await hass.services.async_call('myenergi_history', 'recover_intelligent_rates', {'apply': True}, blocking=True, return_response=True)
        assert applied['applied_slots'] == 1
        saved = await Store(hass, 1, 'myenergi_history').async_load()
        assert all(saved[k] == original[k] for k in original)
        assert saved['intelligent_rate_evidence'] == EVIDENCE
        assert len(add.call_args_list) == 1 and add.call_args.args[1]['unit_of_measurement'] == 'GBP'
        assert add.call_args.args[2][-1]['sum'] == pytest.approx(.852)
        count = add.call_count
        replay = await hass.services.async_call('myenergi_history', 'recover_intelligent_rates', {'apply': True}, blocking=True, return_response=True)
        assert replay['status'] == 'no_change' and add.call_count == count
        # A stale standard event cannot remove the separately saved observation.
        await hass.services.async_call('myenergi_history', 'sync', {}, blocking=True)
        costs = [call.args[2][-1]['sum'] for call in add.call_args_list if call.args[1]['unit_of_measurement'] == 'GBP']
        assert costs[-1] == pytest.approx(.852)
        await integration.async_unload_entry(hass, entry); await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_missing_history_and_disabled_adjustments_never_write(hass):
    entry = MockConfigEntry(domain='myenergi_history', data={'confirm_hourly_average': True, 'allow_adjusted_rates': True})
    entry.add_to_hass(hass); original = {'energy': {'123|' + KEY: 4}, 'rates': {}}
    store = Store(hass, 1, 'myenergi_history'); await store.async_save(copy.deepcopy(original))
    with patch.object(integration, 'retained_observations', AsyncMock(side_effect=RuntimeError('private-upstream-detail'))), patch.object(integration, 'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass, entry)
        with pytest.raises(HomeAssistantError, match='existing data is unchanged') as error:
            await hass.services.async_call('myenergi_history', 'recover_intelligent_rates', {'apply': True}, blocking=True, return_response=True)
        assert 'private-upstream-detail' not in str(error.value)
        assert await store.async_load() == original; add.assert_not_called()
        await integration.async_unload_entry(hass, entry); await entry._async_process_on_unload(hass)
    entry2 = MockConfigEntry(domain='myenergi_history', data={'confirm_hourly_average': True})
    entry2.add_to_hass(hass)
    await integration.async_setup_entry(hass, entry2)
    with pytest.raises(HomeAssistantError, match='accept estimated Intelligent'):
        await hass.services.async_call('myenergi_history', 'recover_intelligent_rates', {'apply': True}, blocking=True, return_response=True)
    assert await store.async_load() == original
    await integration.async_unload_entry(hass, entry2); await entry2._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_discovery_uses_registered_meter_and_retained_event_timestamp(hass):
    from types import SimpleNamespace
    registry = er.async_get(hass)
    prefix = 'octopus_energy_electricity_synthetic-meter_synthetic-point_'
    prev = registry.async_get_or_create('event', 'octopus_energy', prefix + 'previous_day_rates', suggested_object_id='renamed_previous')
    current = registry.async_get_or_create('event', 'octopus_energy', prefix + 'current_day_rates', suggested_object_id='renamed_current')
    registry.async_get_or_create('event', 'octopus_energy', prefix + 'next_day_rates')
    attrs = {'mpan': 'synthetic-point', 'serial_number': 'synthetic-meter', 'is_export': False,
             'event_type': 'octopus_energy_electricity_current_day_rates', 'rates': [
                 {'start': KEY, 'end': (START + timedelta(minutes=30)).isoformat(), 'is_intelligent_adjusted': True, 'value_inc_vat': .066}]}
    hass.states.async_set(prev.entity_id, '2026-12-10T08:00:00Z', {**attrs, 'event_type': 'octopus_energy_electricity_previous_day_rates', 'rates': []})
    # Restoring an old pre-interval event later cannot upgrade its forecast.
    restored = State(current.entity_id, (START - timedelta(hours=1)).isoformat(), attrs, last_updated=START + timedelta(hours=2))
    post = State(current.entity_id, (START + timedelta(hours=1)).isoformat(), attrs, last_updated=START + timedelta(hours=1))
    async def execute(fn): return fn()
    executor = SimpleNamespace(async_add_executor_job=AsyncMock(side_effect=execute))
    with patch('homeassistant.components.recorder.get_instance', return_value=executor), patch('homeassistant.components.recorder.history.get_significant_states', return_value={current.entity_id: [restored, post]}) as query:
        prices, report = await retained_observations(hass, prev.entity_id, {'123|' + KEY: 4}, datetime(2026, 12, 10, tzinfo=UTC), datetime(2026, 12, 10, 12, tzinfo=UTC))
        assert prices[KEY]['gbp_per_kwh'] == .066
        assert set(query.call_args.kwargs['entity_ids']) == {prev.entity_id, current.entity_id}
        assert report['source_entities'] == 2
