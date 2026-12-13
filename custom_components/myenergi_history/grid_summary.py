"""Opt-in local Recorder bridge: provisional live readings, then supplier history."""
import asyncio
import copy
import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import voluptuous as vol
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics, get_metadata, statistics_during_period,
)
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .grid_core import HOUR, merge_hours, statistics

UTC = timezone.utc
UK = ZoneInfo('Europe/London')
DOMAIN = 'myenergi_history'
SOURCE_KEYS = ('historical_energy', 'historical_cost', 'live_energy', 'live_cost')
ENERGY_ID = DOMAIN + ':grid_import_energy'
COST_ID = DOMAIN + ':grid_import_cost'
SERVICE_SCHEMA = vol.Schema({
    **{vol.Optional(key): cv.string for key in SOURCE_KEYS},
    vol.Optional('from_date'): cv.string,
    vol.Optional('enabled', default=True): cv.boolean,
    vol.Optional('apply', default=False): cv.boolean,
    vol.Optional('confirm_same_meter', default=False): cv.boolean,
    vol.Optional('full_refresh', default=False): cv.boolean,
})
_LOGGER = logging.getLogger(__name__)


class GridSummary:
    """Own only two new statistic IDs; never update the input series or Energy prefs."""

    def __init__(self, hass):
        self.hass = hass
        self.store = Store(hass, 1, DOMAIN + '.grid_summary')
        self.data = {}
        self.lock = asyncio.Lock()
        self.stopped = False
        self.failed = False
        self.cancel_timer = None
        self.cancel_start = None

    async def async_initialize(self):
        try:
            self.data = await self.store.async_load() or {}
            if self.data.get('hours'):
                statistics(self.data['hours'], self._start_date(self.data['settings']))
            if self.data.get('settings', {}).get('enabled'):
                self._settings({}, datetime.now(UTC))
                self._start()
        except Exception:
            self.data = {}
            self.failed = True
            _LOGGER.warning('Grid summary settings unavailable; existing source history retained')

    def _settings(self, request, now):
        saved = self.data.get('settings', {})
        settings = {key: request.get(key, saved.get(key)) for key in (*SOURCE_KEYS, 'from_date')}
        settings['enabled'] = request.get('enabled', saved.get('enabled', False))
        if self.data.get('hours') and any(settings[key] != saved.get(key) for key in (*SOURCE_KEYS, 'from_date')):
            raise HomeAssistantError('Existing grid history is bound to its original sources and start date')
        if not settings['enabled']:
            return settings
        if any(not isinstance(settings[key], str) or not settings[key] for key in SOURCE_KEYS):
            raise HomeAssistantError('Select historical and live energy and cost sources for the same import meter')
        ids = [settings[key] for key in SOURCE_KEYS]
        if len(set(ids)) != 4 or any(value.startswith(DOMAIN+':') for value in ids):
            raise HomeAssistantError('Grid inputs must be four distinct original source statistics')
        if any(not settings[key].startswith('sensor.') for key in ('live_energy', 'live_cost')):
            raise HomeAssistantError('Live inputs must be energy and total-cost sensors')
        try:
            start = datetime.combine(date.fromisoformat(settings['from_date']), time.min, UK).astimezone(UTC)
        except (TypeError, ValueError):
            raise HomeAssistantError('Choose the first UK history date to include') from None
        if start >= now or (not self.data.get('hours') and now-start > timedelta(days=366)):
            raise HomeAssistantError('The initial start date must be within the previous 366 days')
        return settings

    @staticmethod
    def _start_date(settings):
        return datetime.combine(date.fromisoformat(settings['from_date']), time.min, UK).astimezone(UTC)

    async def _read_sources(self, settings, start, end):
        ids = {settings[key] for key in SOURCE_KEYS}
        recorder = get_instance(self.hass)
        def read():
            metadata = get_metadata(self.hass, statistic_ids=ids)
            for key in SOURCE_KEYS:
                meta = metadata.get(settings[key], (None, {}))[1]
                if not meta.get('has_sum') or meta.get('unit_of_measurement') != ('kWh' if key.endswith('energy') else 'GBP'):
                    raise HomeAssistantError('Grid inputs need recorded cumulative energy in kWh and costs in GBP')
            rows = statistics_during_period(self.hass, start-HOUR, end, ids, 'hour', {'energy': 'kWh'}, {'sum', 'change'})
            return {key: rows.get(settings[key], []) for key in SOURCE_KEYS}
        return await recorder.async_add_executor_job(read)

    def _publish(self, data):
        energy, cost = statistics(data['hours'], self._start_date(data['settings']))
        for ident, name, unit, unit_class, rows in (
            (ENERGY_ID, 'Grid import energy (live then historical)', 'kWh', 'energy', energy),
            (COST_ID, 'Grid import cost (provisional then historical)', 'GBP', None, cost),
        ):
            async_add_external_statistics(self.hass, {'statistic_id': ident, 'source': DOMAIN,
                'name': name, 'unit_of_measurement': unit, 'unit_class': unit_class,
                'mean_type': StatisticMeanType.NONE, 'has_sum': True}, rows)

    async def _candidate(self, settings, now, *, full=False):
        start = self._start_date(settings)
        end = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        previous = self.data.get('hours', {})
        read_start = start if full or not previous else max(start, end-timedelta(days=7))
        sources = await self._read_sources(settings, read_start, end)
        hours = merge_hours(previous, sources, read_start, end)
        if not hours:
            raise HomeAssistantError('No complete hourly energy and cost pairs are recorded yet')
        candidate = {'settings': settings, 'hours': hours, 'last_success': now.isoformat()}
        statistics(hours, start)  # Validate the complete retained ledger before saving or publishing.
        return candidate

    async def async_configure(self, request):
        async with self.lock:
            if self.stopped:
                raise HomeAssistantError('Grid summary is stopping')
            now = datetime.now(UTC)
            settings = self._settings(request, now)
            if settings['enabled']:
                if request.get('apply') and not request.get('confirm_same_meter'):
                    raise HomeAssistantError('Confirm that all selected sources measure the same whole-home import meter')
                candidate = await self._candidate(settings, now, full=request.get('full_refresh', False))
            else:
                candidate = {**copy.deepcopy(self.data), 'settings': settings}
            report = self.snapshot(now, candidate)
            report['applied'] = bool(request.get('apply'))
            if request.get('apply'):
                if self.stopped:
                    raise HomeAssistantError('Grid summary is stopping')
                await self.store.async_save(candidate)
                if self.stopped:
                    raise HomeAssistantError('Grid summary is stopping')
                self.data, self.failed = candidate, False
                if settings['enabled']:
                    self._publish(candidate)
                    self._start(refresh=False)
                else:
                    self._cancel()
            return report

    async def async_refresh(self, _=None):
        async with self.lock:
            if self.stopped or not self.data.get('settings', {}).get('enabled'):
                return
            try:
                candidate = await self._candidate(self.data['settings'], datetime.now(UTC))
                if self.stopped:
                    return
                await self.store.async_save(candidate)
                if self.stopped:
                    return
                self._publish(candidate)
                self.data, self.failed = candidate, False
            except Exception:
                self.failed = True
                _LOGGER.warning('Grid summary refresh deferred; previous data and original statistics retained')

    def _start(self, *, refresh=True):
        if self.cancel_timer is not None or self.stopped:
            return
        self.cancel_timer = async_track_time_interval(self.hass, self.async_refresh, timedelta(minutes=5))
        if not refresh:
            return
        @callback
        def started(_=None):
            self.cancel_start = None
            self.hass.async_create_background_task(self.async_refresh(), 'Refresh combined grid history')
        if self.hass.is_running:
            started()
        else:
            self.cancel_start = self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)

    def _cancel(self):
        for key in ('cancel_timer', 'cancel_start'):
            cancel = getattr(self, key)
            if cancel is not None:
                cancel()
                setattr(self, key, None)

    def async_stop(self):
        self.stopped = True
        self._cancel()

    async def async_wait(self):
        async with self.lock:
            pass

    def snapshot(self, now, data=None):
        data = self.data if data is None else data
        hours, settings = data.get('hours', {}), data.get('settings', {})
        latest = datetime.fromisoformat(max(hours)) + HOUR if hours else None
        provisional = sum(row['source'] == 'live' for row in hours.values())
        expected = int((now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)-self._start_date(settings))/HOUR) if settings.get('from_date') else 0
        missing = max(0, expected-len(hours))
        state = ('failed' if self.failed and data is self.data else 'disabled' if not settings.get('enabled')
                 else 'stale' if latest is None or now-latest > 2*HOUR else 'incomplete' if missing
                 else 'provisional' if provisional else 'historical')
        return {'state': state, 'historical_hours': len(hours)-provisional, 'provisional_hours': provisional,
                'missing_hours': missing, 'latest_hour_end': latest.isoformat() if latest else None,
                'last_success': data.get('last_success'), 'from_date': settings.get('from_date'),
                'costs_are_provisional': bool(provisional), 'refresh_minutes': 5}
