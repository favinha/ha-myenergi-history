"""Read-only historical CSV importer with optional Octopus rate capture."""
import asyncio
import logging
from datetime import datetime, time, timezone
from pathlib import Path
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.components.recorder.models import StatisticMeanType
from .core import UK, read_usage, read_rates, statistics, read_sessions, reconcile, event_rates

DOMAIN = 'myenergi_history'
_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = vol.Schema({DOMAIN: vol.Schema({vol.Required('confirm_hourly_average'): cv.boolean, vol.Optional('hour', default=8):vol.All(vol.Coerce(int),vol.Range(min=0,max=23)),vol.Optional('minute',default=0):vol.All(vol.Coerce(int),vol.Range(min=0,max=59))})}, extra=vol.ALLOW_EXTRA)

async def async_setup(hass, config):
    if DOMAIN in config:
        hass.async_create_task(hass.config_entries.flow.async_init(DOMAIN,context={'source':config_entries.SOURCE_IMPORT},data=config[DOMAIN]))
    return True

async def async_setup_entry(hass, entry):
    cfg = entry.options or entry.data
    folder = Path(hass.config.path('myenergi_history'))
    store = Store(hass, 1, DOMAIN)
    lock = asyncio.Lock()

    def read_files(cutoff, now):
        folder.mkdir(exist_ok=True)
        data, sessions = {}, {}
        for path in sorted(folder.glob('myenergi-graph-energy-usage-*.csv'), key=lambda p:(p.stat().st_mtime,p.name)):
            data.update(read_usage(path, cutoff))
        for path in sorted(folder.glob('myenergi-charging-sessions-*.csv'), key=lambda p:(p.stat().st_mtime,p.name)):
            sessions.update(read_sessions(path, now))
        rates_path = folder / 'rates.csv'
        return data, sessions, read_rates(rates_path) if rates_path.exists() else {}

    async def sync(_=None):
        if not cfg.get('confirm_hourly_average'):
            _LOGGER.warning('Import disabled until hourly-average interpretation is confirmed')
            return
        async with lock:
            now = datetime.now(UK)
            cutoff = datetime.combine(now.date(),time.min,UK).astimezone(timezone.utc)
            data, sessions, manual = await hass.async_add_executor_job(read_files,cutoff,now)
            old = await store.async_load() or {'energy':{},'rates':{}}
            old['energy'].update(data)
            # Legacy v0.1 rates were exclusively manually supplied.
            if 'manual_rates' not in old:
                old['manual_rates'] = old.pop('rates', {})
            old.setdefault('rates', {})
            old.setdefault('adjusted_rates', {})
            old.setdefault('sessions',{}).update(sessions)
            entity = cfg.get('octopus_rate_entity')
            if entity:
                state = hass.states.get(entity)
                if state is not None:
                    try:
                        items = state.attributes.get('rates',[])
                        base = event_rates(items,cutoff)
                        adjusted = event_rates([r for r in items if r.get('is_intelligent_adjusted')],cutoff,True)
                        # A newly observed rate replaces any previous observation for that slot.
                        for key in base:
                            old['adjusted_rates'].pop(key,None)
                        for key in adjusted:
                            old['rates'].pop(key,None)
                        old['rates'].update(base)
                        old['adjusted_rates'].update(adjusted)
                    except (ValueError,KeyError,TypeError):
                        _LOGGER.warning('Octopus rate attributes invalid; retaining prior rates')
            old.setdefault('manual_rates',{}).update(manual)
            effective = dict(old['rates'])
            if cfg.get('allow_adjusted_rates',False):
                effective.update(old['adjusted_rates'])
            effective.update(old['manual_rates'])
            old['reconciliation'] = reconcile(old['energy'],old['sessions'],cutoff)
            computed = statistics(old['energy'],effective)
            await store.async_save(old)
            for serial,(energy,cost) in computed.items():
                for suffix,unit,unit_class,rows in [('energy','kWh','energy',energy),('estimated_cost','GBP',None,cost)]:
                    if rows is None:
                        _LOGGER.warning('Incomplete historical rates; cost statistics not updated')
                        continue
                    async_add_external_statistics(hass,{'statistic_id':f'{DOMAIN}:zappi_{serial}_{suffix}','source':DOMAIN,'name':f'Zappi {serial} {suffix}','unit_of_measurement':unit,'unit_class':unit_class,'mean_type':StatisticMeanType.NONE,'has_sum':True},rows)

    async def scheduled(now):
        try:
            await sync()
        except Exception:
            _LOGGER.error('Historical energy import failed; check input CSV schemas and logs')

    hass.services.async_register(DOMAIN,'sync',sync,schema=vol.Schema({}))
    # HA time-change helper uses HA local time, so use a UTC hourly callback and
    # check the UK wall clock independently of HA's configured zone and DST.
    async def hourly(now):
        local = now.astimezone(UK)
        if local.hour == 8 and local.minute == 0:
            await scheduled(now)
    from homeassistant.helpers.event import async_track_utc_time_change
    entry.async_on_unload(async_track_utc_time_change(hass,hourly,minute=0,second=0))
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True

async def _reload(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)

async def async_unload_entry(hass,entry):
    hass.services.async_remove(DOMAIN,'sync')
    return True
