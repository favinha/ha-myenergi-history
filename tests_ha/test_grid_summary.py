"""Opt-in publishing, real Store persistence, source guards and unload behavior."""
import copy
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.myenergi_history.grid_summary import COST_ID, ENERGY_ID, GridSummary, SOURCE_KEYS

NOW = datetime(2026, 12, 12, 3, tzinfo=timezone.utc)
START = NOW-timedelta(hours=3)
SETTINGS = {'historical_energy': 'octopus_energy:synthetic_import',
            'historical_cost': 'octopus_energy:synthetic_cost',
            'live_energy': 'sensor.synthetic_import', 'live_cost': 'sensor.synthetic_cost',
            'from_date': '2026-12-12', 'enabled': True}


def counter(values):
    total = 100
    rows = [{'start': (START-timedelta(hours=1)).timestamp(), 'sum': total}]
    for i, value in enumerate(values):
        total += value
        rows.append({'start': (START+timedelta(hours=i)).timestamp(), 'sum': total})
    return rows


def sources(complete=False):
    return {'historical_energy': counter([4, 5, 6.02] if complete else [4, 5]),
            'historical_cost': counter([.26, .33, .39732] if complete else [.26, .33]),
            'live_energy': counter([4.01, 4.99, 6]), 'live_cost': counter([1.4, 1.8, 2.1])}


@pytest.mark.asyncio
async def test_preview_never_writes_and_apply_persists_two_new_series_then_recovers(hass, freezer):
    freezer.move_to(NOW)
    monitor = GridSummary(hass)
    original = sources()
    with patch.object(monitor, '_read_sources', new=AsyncMock(return_value=original)), \
         patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics') as publish:
        await monitor.async_initialize()
        preview = await monitor.async_configure(SETTINGS)
        assert preview['state'] == 'provisional' and not preview['applied']
        assert await monitor.store.async_load() is None
        publish.assert_not_called()
        with pytest.raises(HomeAssistantError, match='Confirm'):
            await monitor.async_configure({**SETTINGS, 'apply': True})
        applied = await monitor.async_configure({**SETTINGS, 'apply': True, 'confirm_same_meter': True})
        assert applied['historical_hours'] == 2 and applied['provisional_hours'] == 1
        assert applied['latest_hour_end'] == NOW.isoformat() and applied['missing_hours'] == 0
        assert {call.args[1]['statistic_id'] for call in publish.call_args_list} == {ENERGY_ID, COST_ID}
        assert publish.call_args_list[-1].args[2][-1]['sum'] == pytest.approx(2.69)
        saved = copy.deepcopy(await monitor.store.async_load())
        assert saved['settings'] == SETTINGS and len(saved['hours']) == 3
        assert all(value not in str(applied) for value in SETTINGS.values() if isinstance(value, str) and ':' in value)
        monitor.async_stop()
    restarted = GridSummary(hass)
    with patch.object(restarted, '_read_sources', new=AsyncMock(return_value=sources(True))), \
         patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics') as publish:
        await restarted.async_initialize()
        assert restarted.data['settings'] == saved['settings']
        assert list(restarted.data['hours'].items())[:2] == list(saved['hours'].items())[:2]
        await restarted.async_refresh()
        assert restarted.snapshot(NOW)['state'] == 'historical'
        assert publish.call_args_list[-1].args[2][-1]['sum'] == pytest.approx(.98732)
        # No upstream source is a publication target, including after recovery.
        assert {call.args[1]['statistic_id'] for call in publish.call_args_list} == {ENERGY_ID, COST_ID}
        await restarted.async_configure({'enabled': False, 'apply': True})
        assert restarted.cancel_timer is None and restarted.snapshot(NOW)['state'] == 'disabled'
        count = publish.call_count
        await restarted.async_refresh()
        assert publish.call_count == count
        assert len((await restarted.store.async_load())['hours']) == 3
        restarted.async_stop(); restarted.async_stop()
    assert original == sources()


@pytest.mark.asyncio
async def test_invalid_binding_and_failed_refresh_preserve_store_and_published_history(hass, freezer):
    freezer.move_to(NOW)
    monitor = GridSummary(hass)
    with patch.object(monitor, '_read_sources', new=AsyncMock(return_value=sources())), \
         patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics') as publish:
        await monitor.async_configure({**SETTINGS, 'apply': True, 'confirm_same_meter': True})
        saved = copy.deepcopy(await monitor.store.async_load())
        publish.reset_mock()
        for request in ({'live_energy': 'sensor.another_meter'}, {'from_date': '2026-12-11'},
                        {'enabled': False, 'live_energy': 'sensor.another_meter'},
                        {'historical_energy': ENERGY_ID}, {'live_energy': SETTINGS['live_cost']}):
            with pytest.raises(HomeAssistantError):
                await monitor.async_configure({**request, 'apply': True, 'confirm_same_meter': True})
        with patch.object(monitor, '_read_sources', new=AsyncMock(side_effect=RuntimeError('private source error'))):
            await monitor.async_refresh()
        assert monitor.snapshot(NOW)['state'] == 'failed'
        assert await monitor.store.async_load() == saved
        publish.assert_not_called()
        monitor.async_stop()
        with pytest.raises(HomeAssistantError, match='stopping'):
            await monitor.async_configure(SETTINGS)


@pytest.mark.asyncio
async def test_disabled_startup_does_no_recorder_queries_and_stale_data_not_zero(hass, freezer):
    freezer.move_to(NOW)
    monitor = GridSummary(hass)
    with patch.object(monitor, '_read_sources', new=AsyncMock(return_value=sources())) as read, \
         patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics'):
        await monitor.async_initialize()
        await monitor.async_refresh()
        read.assert_not_called()
        assert monitor.snapshot(NOW)['state'] == 'disabled'
        await monitor.async_configure({**SETTINGS, 'apply': True, 'confirm_same_meter': True})
        future = NOW+timedelta(hours=3)
        assert monitor.snapshot(future)['state'] == 'stale'
        assert monitor.snapshot(future)['missing_hours'] == 3
        monitor.async_stop()


@pytest.mark.asyncio
async def test_recorder_adapter_checks_units_and_reads_only_selected_statistics(hass):
    monitor = GridSummary(hass)
    async def executor(fn):
        return fn()
    metadata = {SETTINGS[key]: (i, {'has_sum': True, 'unit_of_measurement': 'kWh' if key.endswith('energy') else 'GBP'})
                for i, key in enumerate(SOURCE_KEYS)}
    rows = {SETTINGS[key]: value for key, value in sources().items()}
    with patch('custom_components.myenergi_history.grid_summary.get_instance', return_value=SimpleNamespace(async_add_executor_job=executor)), \
         patch('custom_components.myenergi_history.grid_summary.get_metadata', return_value=metadata), \
         patch('custom_components.myenergi_history.grid_summary.statistics_during_period', return_value=rows) as read:
        assert await monitor._read_sources(SETTINGS, START, NOW) == sources()
        assert read.call_args.args[1:5] == (START-timedelta(hours=1), NOW, {SETTINGS[k] for k in SOURCE_KEYS}, 'hour')
        assert read.call_args.args[5:] == ({'energy': 'kWh'}, {'sum', 'change'})
        metadata[SETTINGS['live_energy']][1]['unit_of_measurement'] = 'Wh'
        with pytest.raises(HomeAssistantError, match='kWh'):
            await monitor._read_sources(SETTINGS, START, NOW)
        assert read.call_count == 1


@pytest.mark.asyncio
async def test_five_minute_refresh_and_unload_during_read_cannot_publish(hass, freezer):
    freezer.move_to(NOW)
    monitor = GridSummary(hass)
    with patch.object(monitor, '_read_sources', new=AsyncMock(return_value=sources())) as read, \
         patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics') as publish:
        await monitor.async_configure({**SETTINGS, 'apply': True, 'confirm_same_meter': True})
        read.return_value = sources(True)
        future = NOW+timedelta(minutes=5)
        freezer.move_to(future); async_fire_time_changed(hass, future)
        await hass.async_block_till_done()
        assert monitor.snapshot(future)['historical_hours'] == 3
        assert monitor.snapshot(future)['provisional_hours'] == 0
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked(*args):
            entered.set(); await release.wait(); return sources(True)
        read.side_effect = blocked
        pending = asyncio.create_task(monitor.async_refresh())
        await entered.wait()
        publish.reset_mock()
        saved = copy.deepcopy(await monitor.store.async_load())
        monitor.async_stop(); release.set()
        await pending; await monitor.async_wait()
        assert await monitor.store.async_load() == saved
        publish.assert_not_called()
        assert monitor.cancel_timer is None and monitor.cancel_start is None


@pytest.mark.asyncio
async def test_corrupt_retained_grid_data_fails_locally_without_publishing(hass):
    monitor = GridSummary(hass)
    await monitor.store.async_save({'settings': SETTINGS, 'hours': {'broken': {'energy': 1}}})
    with patch('custom_components.myenergi_history.grid_summary.async_add_external_statistics') as publish:
        await monitor.async_initialize()
        assert monitor.snapshot(NOW)['state'] == 'failed'
        assert monitor.cancel_timer is None
        publish.assert_not_called()
        assert (await monitor.store.async_load())['hours'] == {'broken': {'energy': 1}}
