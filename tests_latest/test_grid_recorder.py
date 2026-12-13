"""Current HA Recorder acceptance for first-ever and sparse supplier statistics."""
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant import loader
from homeassistant.helpers import recorder as recorder_helper
from homeassistant.setup import async_setup_component
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics, async_import_statistics, statistics_during_period,
)
from custom_components.myenergi_history.grid_summary import GridSummary, ENERGY_ID, COST_ID


class RealRecorderGrid(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_energy_api_first_day_and_sparse_boundary_without_live_spikes(self):
        utc, uk = timezone.utc, ZoneInfo('Europe/London')
        first = datetime.now(uk).date()-timedelta(days=3)
        start = datetime.combine(first, datetime.min.time(), uk).astimezone(utc)
        end = start+timedelta(hours=72)
        settings = {'historical_energy': 'octopus_energy:boundary_energy',
                    'historical_cost': 'octopus_energy:boundary_cost',
                    'live_energy': 'sensor.boundary_energy', 'live_cost': 'sensor.boundary_cost',
                    'from_date': first.isoformat(), 'enabled': True}
        with tempfile.TemporaryDirectory() as folder:
            hass = HomeAssistant(folder)
            hass.config_entries = SimpleNamespace(async_entries=lambda *args, **kwargs: [])
            monitor = GridSummary(hass)
            try:
                loader.async_setup(hass)
                recorder_helper.async_initialize_recorder(hass)
                self.assertTrue(await async_setup_component(hass, 'recorder', {
                    'recorder': {'db_url': 'sqlite:///'+str(Path(folder)/'recorder.db')}}))
                await hass.async_start()
                recorder = get_instance(hass)
                await recorder.async_block_till_done()
                inputs = {
                    'historical_energy': [(0, 4.942), (23, 73.487), (48, 77.954), (71, 150.593)],
                    'historical_cost': [(0, .3267), (23, 18.083718), (48, 18.378738), (71, 35.983338)],
                    'live_energy': [(2, 100), (4, 105)],
                    'live_cost': [(2, 10), (4, 12)],
                }
                for key, values in inputs.items():
                    metadata = {'statistic_id': settings[key], 'source': 'recorder' if key.startswith('live') else 'octopus_energy',
                                'name': 'Synthetic boundary '+key, 'unit_of_measurement': 'kWh' if key.endswith('energy') else 'GBP',
                                'unit_class': 'energy' if key.endswith('energy') else None,
                                'mean_type': StatisticMeanType.NONE, 'has_sum': True}
                    rows = [{'start': start+timedelta(hours=hour), 'sum': total, 'state': total} for hour, total in values]
                    (async_import_statistics if key.startswith('live') else async_add_external_statistics)(hass, metadata, rows)
                await recorder.async_block_till_done()
                read = partial(statistics_during_period, hass, start, end, set(settings[k] for k in inputs), 'hour', {'energy': 'kWh'}, {'sum', 'change'})
                source_before = await recorder.async_add_executor_job(read)
                self.assertAlmostEqual(source_before[settings['historical_energy']][0]['change'], 4.942)
                self.assertAlmostEqual(source_before[settings['historical_energy']][2]['change'], 4.467)
                report = await monitor.async_configure({**settings, 'apply': True, 'confirm_same_meter': True})
                await recorder.async_block_till_done()
                self.assertEqual((report['historical_hours'], report['provisional_hours']), (4, 0))
                self.assertTrue(report['missing_hours'])
                self.assertEqual(await recorder.async_add_executor_job(read), source_before)
                derived = await recorder.async_add_executor_job(partial(statistics_during_period,
                    hass, start, end, {ENERGY_ID, COST_ID}, 'day', None, {'change'}))
                self.assertEqual(len(derived[ENERGY_ID]), 2)
                for row, expected in zip(derived[ENERGY_ID], (73.487, 77.106), strict=True):
                    self.assertAlmostEqual(row['change'], expected)
                for row, expected in zip(derived[COST_ID], (18.083718, 17.89962), strict=True):
                    self.assertAlmostEqual(row['change'], expected)
            finally:
                monitor.async_stop()
                await monitor.async_wait()
                await hass.async_stop(force=True)
