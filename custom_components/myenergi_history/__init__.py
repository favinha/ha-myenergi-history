"""Read-only historical CSV importer with optional Octopus rate capture."""
import asyncio
import copy
import logging
from datetime import datetime, time, timezone, timedelta
from functools import partial
from pathlib import Path
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store
from homeassistant.core import SupportsResponse, callback
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, Platform
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.components.recorder.models import StatisticMeanType
from .credentials import REF
from .ha_auth import async_setup_portal, async_unload_portal, async_remove_portal
from .downloads import HistoryDownloads
from .history import merge_downloaded_energy, remember_statistic_baselines, apply_saved_corrections, correct_cached_zeros
from .rate_recovery import RateRecovery, missing_slots
from .intelligent import effective_rates, recovery_plan, retained_observations
from .octopus_csv import parse_export, merge_export, charger_rates, supplier_statistics, coverage
from .octopus_ev import EVHistoryDownloads, EVHistoryError
from .ev_status import EVStatusMonitor
from .ev_notifications import EVHistoryNotifications
from .grid_summary import GridSummary, SERVICE_SCHEMA as GRID_SERVICE_SCHEMA
from .rate_recovery import RateRecoveryError
from .portal import PortalAuthError, PortalError
from .core import UK, read_usage, read_rates, statistics, read_sessions, reconcile, merge_rate_snapshot, missing_rate_slots

DOMAIN = 'myenergi_history'
_LOGGER = logging.getLogger(__name__)
_SYNC_RUNTIME = 'myenergi_history.sync_runtime'
CONFIG_SCHEMA = vol.Schema({DOMAIN: vol.Schema({vol.Required('confirm_hourly_average'): cv.boolean, vol.Optional('hour', default=8):vol.All(vol.Coerce(int),vol.Range(min=0,max=23)),vol.Optional('minute',default=0):vol.All(vol.Coerce(int),vol.Range(min=0,max=59))})}, extra=vol.ALLOW_EXTRA)

async def async_setup(hass, config):
    if DOMAIN in config:
        hass.async_create_task(hass.config_entries.flow.async_init(DOMAIN,context={'source':config_entries.SOURCE_IMPORT},data=config[DOMAIN]))
    return True

async def async_setup_entry(hass, entry):
    cfg = {**entry.data, **entry.options}
    await async_setup_portal(hass, entry, cfg.get(REF))
    portal = hass.data.get('myenergi_history.portal_runtime', {}).get(entry.entry_id)
    downloads = HistoryDownloads(hass, portal)
    folder = Path(hass.config.path('myenergi_history'))
    store = Store(hass, 1, DOMAIN)
    rates_recovery = RateRecovery(hass, cfg.get('octopus_rate_entity'))
    ev_downloads = EVHistoryDownloads(hass, cfg.get('octopus_rate_entity'))
    status_monitor = EVStatusMonitor(hass, entry.entry_id, store, cfg.get('automatic_octopus_ev_history'))
    await status_monitor.async_initialize()
    grid_summary = GridSummary(hass)
    await grid_summary.async_initialize()
    entry.async_on_unload(grid_summary.async_stop)
    lock = asyncio.Lock()
    sync_state = {'downloads': downloads, 'lock': lock, 'stopped': False}

    def calculated(ledger):
        return statistics(ledger['energy'], effective_rates(ledger, cfg.get('allow_adjusted_rates', False)),
                          ledger.get('statistic_baselines'), charger_rates(ledger, cfg.get('allow_adjusted_rates', False)))

    def publish_cost(serial, suffix, rows):
        async_add_external_statistics(hass, {'statistic_id': f'{DOMAIN}:zappi_{serial}_{suffix}', 'source': DOMAIN,
            'name': f'Zappi {serial} ' + ('Octopus reported EV estimated cost' if suffix == 'octopus_ev_estimated_cost' else 'estimated_cost'),
            'unit_of_measurement': 'GBP', 'unit_class': None, 'mean_type': StatisticMeanType.NONE, 'has_sum': True}, rows)

    def read_files(cutoff, now):
        folder.mkdir(exist_ok=True)
        data, sessions = {}, {}
        for path in sorted(folder.glob('myenergi-graph-energy-usage-*.csv'), key=lambda p:(p.stat().st_mtime,p.name)):
            data.update(read_usage(path, cutoff, timestamp_zone=cfg.get('usage_csv_timezone', 'Europe/London')))
        for path in sorted(folder.glob('myenergi-charging-sessions-*.csv'), key=lambda p:(p.stat().st_mtime,p.name)):
            sessions.update(read_sessions(path, now))
        rates_path = folder / 'rates.csv'
        return data, sessions, read_rates(rates_path) if rates_path.exists() else {}

    async def sync(_=None, *, rate_snapshot=None, recover_rates=False, correction_hours=None, correction_serial=None):
        if not cfg.get('confirm_hourly_average'):
            _LOGGER.warning('Import disabled until hourly-average interpretation is confirmed')
            return
        async with lock:
            if sync_state['stopped']:
                return
            event_only = rate_snapshot is not None
            now = datetime.now(UK)
            cutoff = datetime.combine(now.date(),time.min,UK).astimezone(timezone.utc)
            data, sessions, manual = await hass.async_add_executor_job(read_files,cutoff,now)
            old = copy.deepcopy(await store.async_load() or {'energy':{},'rates':{}})
            remember_statistic_baselines(old, data)
            try:
                remote, remote_sessions = await downloads.async_cached()
            except PortalError:
                remote, remote_sessions = {}, {}
                _LOGGER.warning('Downloaded history unavailable; retaining previous data and CSV imports')
            merge_downloaded_energy(old, remote, data)
            apply_saved_corrections(old, data)
            corrected = 0
            if correction_hours is not None:
                try:
                    corrected = correct_cached_zeros(old, remote, correction_hours, now, correction_serial)
                except ValueError as error:
                    raise HomeAssistantError(str(error)) from None
            # Legacy v0.1 rates were exclusively manually supplied.
            if 'manual_rates' not in old:
                old['manual_rates'] = old.pop('rates', {})
            old.setdefault('rates', {})
            old.setdefault('adjusted_rates', {})
            old.setdefault('sessions',{}).update(remote_sessions)
            old['sessions'].update(sessions)
            entity = cfg.get('octopus_rate_entity')
            if entity:
                # Recover only retained Recorder event attributes. Older history
                # fills gaps; it must never overwrite an existing observation.
                if rate_snapshot is None:
                    try:
                        history = await get_instance(hass).async_add_executor_job(
                            partial(get_significant_states, hass, now - timedelta(days=90),
                                    now, entity_ids=[entity], include_start_time_state=False,
                                    significant_changes_only=False, no_attributes=False))
                        recovered, recovered_adjusted = {}, {}
                        for previous in history.get(entity, []):
                            try:
                                merge_rate_snapshot(recovered, recovered_adjusted,
                                                    previous.attributes.get('rates', []), cutoff)
                            except (ValueError, KeyError, TypeError, AttributeError):
                                continue
                        for source, target in ((recovered, old['rates']),
                                               (recovered_adjusted, old['adjusted_rates'])):
                            for key, rate in source.items():
                                if key not in old['rates'] and key not in old['adjusted_rates']:
                                    target[key] = rate
                    except Exception:
                        _LOGGER.warning('Unable to recover Octopus rate history; continuing with available rates')
                    state = hass.states.get(entity)
                    rate_snapshot = state.attributes.get('rates', []) if state is not None else []
                try:
                    merge_rate_snapshot(old['rates'], old['adjusted_rates'], rate_snapshot, cutoff)
                except (ValueError, KeyError, TypeError, AttributeError):
                    _LOGGER.warning('Octopus rate attributes invalid; retaining prior rates')
            old.setdefault('manual_rates',{}).update(manual)
            effective = effective_rates(old, cfg.get('allow_adjusted_rates', False))
            recovery_result = {}
            if recover_rates or (cfg.get('automatic_rate_recovery') and not event_only):
                recovered, recovery_result = await rates_recovery.async_recover(old['energy'], effective, old.setdefault('rate_recovery',{}), now)
                for key, value in recovered.items():
                    if key not in effective:
                        old['rates'][key] = value
                        effective[key] = value
            if cfg.get('automatic_rate_recovery'):
                rates_recovery.pending = bool(missing_slots(old['energy'], effective))
            old['reconciliation'] = reconcile(old['energy'],old['sessions'],cutoff)
            specific = charger_rates(old, cfg.get('allow_adjusted_rates', False))
            missing = missing_rate_slots(old['energy'], effective, specific)
            _LOGGER.info('Historical energy sync: %d hourly records, %d sessions, %d effective tariff slots, %d missing charging tariff slots',
                         len(old['energy']), len(old['sessions']), len(effective), missing)
            computed = statistics(old['energy'],effective,old.get('statistic_baselines'),specific)
            await store.async_save(old)
            for serial,(energy,cost) in computed.items():
                for suffix,unit,unit_class,rows in [('energy','kWh','energy',energy),('estimated_cost','GBP',None,cost)]:
                    if rows is None:
                        _LOGGER.warning('Incomplete historical rates; cost statistics not updated (%d missing charging tariff slots across all chargers)', missing)
                        continue
                    async_add_external_statistics(hass,{'statistic_id':f'{DOMAIN}:zappi_{serial}_{suffix}','source':DOMAIN,'name':f'Zappi {serial} {suffix}','unit_of_measurement':unit,'unit_class':unit_class,'mean_type':StatisticMeanType.NONE,'has_sum':True},rows)
            for serial, rows in supplier_statistics(old).items():
                if rows is not None:
                    publish_cost(serial, 'octopus_ev_estimated_cost', rows)
            return {**recovery_result, 'corrected_hours': corrected, 'stored_hours':len(old['energy']),
                    'missing_rate_slots':missing, 'published_cost_series':sum(cost is not None for _,cost in computed.values())}

    async def service_recover_rates(call):
        return await sync(recover_rates=True)

    async def service_grid_summary(call):
        return await grid_summary.async_configure(call.data)

    async def service_intelligent_rates(call):
        if not cfg.get('confirm_hourly_average') or not cfg.get('allow_adjusted_rates'):
            raise HomeAssistantError('Confirm hourly energy and accept estimated Intelligent adjusted rates first')
        async with lock:
            if sync_state['stopped']:
                raise HomeAssistantError('Historical integration is stopping')
            now = datetime.now(UK)
            cutoff = datetime.combine(now.date(), time.min, UK).astimezone(timezone.utc)
            old = copy.deepcopy(await store.async_load() or {})
            if not old.get('energy'):
                raise HomeAssistantError('Import historical energy before recovering discounts')
            try:
                observations, report = await retained_observations(hass, cfg.get('octopus_rate_entity'), old['energy'], cutoff, now)
            except Exception:
                raise HomeAssistantError('Retained Octopus rate history unavailable; existing data is unchanged') from None
            pending, conflicts = recovery_plan(old, observations)
            before = calculated(old)
            candidate = copy.deepcopy(old)
            candidate.setdefault('intelligent_rate_evidence', {}).update(pending)
            after = calculated(candidate)
            def total_cost(computed):
                return sum(cost[-1]['sum'] for _, cost in computed.values()) if all(cost is not None for _, cost in computed.values()) else None
            previous_cost, revised_cost = total_cost(before), total_cost(after)
            apply = call.data.get('apply', False)
            if apply and pending:
                await store.async_save(candidate)
                # This action never imports CSVs, downloads data or writes energy rows.
                for serial, (_, cost) in after.items():
                    if cost is not None:
                        async_add_external_statistics(hass, {'statistic_id': f'{DOMAIN}:zappi_{serial}_estimated_cost', 'source': DOMAIN,
                            'name': f'Zappi {serial} estimated_cost', 'unit_of_measurement': 'GBP', 'unit_class': None,
                            'mean_type': StatisticMeanType.NONE, 'has_sum': True}, cost)
            return {**report, 'conflicting_slots': report['conflicting_slots'] + conflicts,
                    'status': 'applied' if apply and pending else 'no_change' if not pending else 'preview',
                    'eligible_observed_slots': len(observations), 'recoverable_slots': len(pending),
                    'applied_slots': len(pending) if apply else 0,
                    'estimated_saving_gbp': previous_cost - revised_cost if previous_cost is not None and revised_cost is not None else None}

    async def service_import_ev(call):
        if not cfg.get('confirm_hourly_average') or not cfg.get('allow_adjusted_rates'):
            raise HomeAssistantError('Confirm hourly energy and accept estimated Intelligent adjusted rates first')
        apply = call.data.get('apply', False)
        if apply and not call.data.get('confirm_same_account'):
            raise HomeAssistantError('Confirm the export belongs to this charger and the configured Octopus import account')
        filename = call.data['filename']
        if Path(filename).name != filename or not filename.startswith('octopus-home-ev-') or not filename.endswith('.csv'):
            raise HomeAssistantError('Choose an octopus-home-ev-*.csv file in the integration CSV folder')
        async with lock:
            if sync_state['stopped']:
                raise HomeAssistantError('Historical integration is stopping')
            old = copy.deepcopy(await store.async_load() or {})
            known = {key.split('|')[0] for key in old.get('energy', {})}
            serial = call.data.get('charger_serial') or (next(iter(known)) if len(known) == 1 else None)
            if serial not in known:
                raise HomeAssistantError('Select exactly one charger with imported energy')
            now = datetime.now(UK)
            cutoff = datetime.combine(now.date(), time.min, UK).astimezone(timezone.utc)
            def read_export():
                source = folder / filename
                if source.is_symlink() or source.resolve().parent != folder.resolve():
                    raise ValueError('CSV must be inside the integration folder')
                if source.stat().st_size > 5 * 1024 * 1024:
                    raise ValueError('CSV is too large')
                return parse_export(source.read_bytes(), cutoff)
            try:
                records, digest = await hass.async_add_executor_job(read_export)
            except (OSError, ValueError, UnicodeError):
                raise HomeAssistantError('Home/EV CSV validation failed; existing data is unchanged') from None
            candidate, changed = merge_export(old, serial, records, digest, now)
            before, after = calculated(old), calculated(candidate)
            source_before, source_after = supplier_statistics(old), supplier_statistics(candidate)
            def cost_total(computed):
                cost = computed[serial][1]
                return cost[-1]['sum'] if cost is not None else None
            previous_cost, revised_cost = cost_total(before), cost_total(after)
            published = 0
            if apply and changed:
                await store.async_save(candidate)
                if after[serial][1] is not None and before[serial][1] != after[serial][1]:
                    publish_cost(serial, 'estimated_cost', after[serial][1]); published += 1
                if source_after[serial] is not None and source_before.get(serial) != source_after[serial]:
                    publish_cost(serial, 'octopus_ev_estimated_cost', source_after[serial]); published += 1
            return {**coverage(old['energy'], charger_rates(candidate, True)),
                    'status': 'applied' if apply and changed else 'preview' if changed else 'no_change',
                    'source_sha256': digest, 'source_half_hours': len(records), 'changed_records': changed,
                    'applied_records': changed if apply else 0, 'published_cost_series': published,
                    'supplier_series_complete': source_after[serial] is not None,
                    'source_ev_kwh': sum(row['consumption_kwh'] for row in records.values()),
                    'source_ev_estimated_cost_gbp': sum(row['cost_gbp'] for row in records.values()),
                    'prior_zappi_estimated_cost_gbp': previous_cost, 'new_zappi_estimated_cost_gbp': revised_cost,
                    'zappi_cost_change_gbp': revised_cost - previous_cost if previous_cost is not None and revised_cost is not None else None}

    async def service_correct_zeros(call):
        if not cfg.get('confirm_hourly_average'):
            raise HomeAssistantError('Confirm the hourly energy interpretation before correcting history')
        return await sync(correction_hours=call.data['hours'], correction_serial=call.data.get('charger_serial'))

    async def download_ev(*, apply=False, day=None, confirmed=False):
        if not cfg.get('confirm_hourly_average') or not cfg.get('allow_adjusted_rates'):
            raise HomeAssistantError('Confirm hourly energy and accept estimated Intelligent adjusted rates first')
        if apply and not (confirmed or cfg.get('automatic_octopus_ev_history')):
            raise HomeAssistantError('Confirm this Octopus import account belongs to the cached charger')
        async with lock:
            if sync_state['stopped']:
                raise HomeAssistantError('Historical integration is stopping')
            old = copy.deepcopy(await store.async_load() or {})
            if not old.get('energy'):
                raise HomeAssistantError('Import historical energy before downloading EV estimates')
            try:
                candidate, report = await ev_downloads.async_prepare(old, datetime.now(UK), day=day)
            except (EVHistoryError, RateRecoveryError) as error:
                raise HomeAssistantError(str(error)) from None
            except (ValueError, TypeError):
                raise HomeAssistantError('Choose a valid completed UK day') from None
            before, after = calculated(old), calculated(candidate)
            source_before, source_after = supplier_statistics(old), supplier_statistics(candidate)
            serial = next(iter(after))
            previous = before[serial][1]
            revised = after[serial][1]
            published = 0
            if apply and candidate != old:
                await store.async_save(candidate)
                if revised is not None and previous != revised:
                    publish_cost(serial, 'estimated_cost', revised); published += 1
                for device, rows in source_after.items():
                    if rows is not None and rows != source_before.get(device):
                        publish_cost(device, 'octopus_ev_estimated_cost', rows); published += 1
            if apply:
                await status_monitor.async_result()
            status = report['status']
            if status == 'downloaded':
                status = ('applied' if apply else 'preview') if report['changed_records'] else 'no_change'
            source_days = [key.split('|')[1] for key in candidate.get('octopus_ev_records', {})]
            return {**report, 'status': status, 'applied_records': report['changed_records'] if apply else 0,
                    'published_cost_series': published, 'supplier_series_complete': bool(source_after) and all(r is not None for r in source_after.values()),
                    'latest_imported_interval': max(source_days) if source_days else None,
                    'prior_zappi_estimated_cost_gbp': previous[-1]['sum'] if previous else None,
                    'new_zappi_estimated_cost_gbp': revised[-1]['sum'] if revised else None}

    async def service_download_ev(call):
        return await download_ev(apply=call.data.get('apply', False), day=call.data.get('day'),
                                 confirmed=call.data.get('confirm_same_account', False))


    async def download_and_sync(*, full_backfill=False):
        if not cfg.get('confirm_hourly_average'):
            raise HomeAssistantError('Confirm the hourly energy interpretation before downloading history')
        failure = None
        try:
            result = await downloads.async_pull(datetime.now(UK), full_backfill=full_backfill)
            if result.get('gap_observations'):
                _LOGGER.warning('Downloaded history has %d missing-hour or ambiguous-session observations; values were not filled', result['gap_observations'])
        except PortalError as error:
            failure = error
            if isinstance(error, PortalAuthError):
                entry.async_start_reauth(hass)
            _LOGGER.warning('Portal download stopped; previous history and CSV imports remain available')
        await sync()
        if failure is not None:
            raise HomeAssistantError(str(failure)) from None
        return result

    async def service_download(call):
        return await download_and_sync(full_backfill=call.data.get('full_backfill', False))

    async def service_sync(call):
        if cfg.get('automatic_downloads'):
            await download_and_sync()
        else:
            await sync()

    async def scheduled(now):
        try:
            await service_sync(None)
        except Exception:
            _LOGGER.error('Historical energy sync stopped; previous data remains available')

    hass.services.async_register(DOMAIN,'sync',service_sync,schema=vol.Schema({}))
    hass.services.async_register(DOMAIN, 'configure_grid_summary', service_grid_summary,
                                 schema=GRID_SERVICE_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'download_history', service_download,
                                 schema=vol.Schema({vol.Optional('full_backfill', default=False): cv.boolean}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'recover_rates', service_recover_rates,
                                 schema=vol.Schema({}), supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'recover_intelligent_rates', service_intelligent_rates,
                                 schema=vol.Schema({vol.Optional('apply', default=False): cv.boolean}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'import_octopus_ev_history', service_import_ev,
                                 schema=vol.Schema({vol.Required('filename'): cv.string,
                                     vol.Optional('charger_serial'): cv.string,
                                     vol.Optional('apply', default=False): cv.boolean,
                                     vol.Optional('confirm_same_account', default=False): cv.boolean}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'download_octopus_ev_history', service_download_ev,
                                 schema=vol.Schema({vol.Optional('day'): cv.string,
                                     vol.Optional('apply', default=False): cv.boolean,
                                     vol.Optional('confirm_same_account', default=False): cv.boolean}),
                                 supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, 'correct_cached_zeros', service_correct_zeros,
                                 schema=vol.Schema({vol.Required('hours'):vol.All(cv.ensure_list,[cv.string]), vol.Optional('charger_serial'):cv.string}),
                                 supports_response=SupportsResponse.OPTIONAL)
    # HA time-change helper uses HA local time, so use a UTC hourly callback and
    # check the UK wall clock independently of HA's configured zone and DST.
    async def hourly(now):
        local = now.astimezone(UK)
        if local.hour == 8 and local.minute == 0:
            await scheduled(now)
    from homeassistant.helpers.event import async_track_utc_time_change, async_track_state_change_event, async_track_time_interval
    entity = cfg.get('octopus_rate_entity')
    if entity:
        async def rate_updated(event):
            state = event.data.get('new_state')
            previous = event.data.get('old_state')
            if state is None or state.state in ('unknown', 'unavailable'):
                return
            items = state.attributes.get('rates')
            if not items or (previous is not None and items == previous.attributes.get('rates')):
                return
            try:
                await sync(rate_snapshot=items)
            except Exception:
                _LOGGER.error('Octopus event-triggered historical sync failed; check input files and logs')
        entry.async_on_unload(async_track_state_change_event(hass, [entity], rate_updated))
    entry.async_on_unload(async_track_utc_time_change(hass,hourly,minute=0,second=0))
    async def recover(now, *, pending_only=True):
        try:
            if cfg.get('automatic_downloads') and await downloads.async_due(now, pending_only=pending_only):
                await download_and_sync()
            elif cfg.get('automatic_rate_recovery') and (not pending_only or rates_recovery.due(now)):
                await sync(recover_rates=True)
        except Exception:
            _LOGGER.warning('Portal history recovery deferred; previous data remains available')
        if cfg.get('automatic_octopus_ev_history') and not sync_state['stopped']:
            try:
                report = await download_ev(apply=True)
                _LOGGER.info('Octopus EV history: %s, %d changed intervals', report['status'], report['changed_records'])
            except Exception:
                await status_monitor.async_failure()
                _LOGGER.warning('Octopus EV history deferred; existing energy and cost history retained')

    if cfg.get('automatic_downloads') or cfg.get('automatic_rate_recovery') or cfg.get('automatic_octopus_ev_history'):
        entry.async_on_unload(async_track_time_interval(hass, recover, timedelta(minutes=15)))
        remove_started = None

        @callback
        def started(_=None):
            nonlocal remove_started
            remove_started = None  # The one-shot listener has already removed itself.
            entry.async_create_background_task(hass, recover(datetime.now(UK), pending_only=False),
                                                'Download myenergi historical data')

        @callback
        def cancel_startup():
            nonlocal remove_started
            if remove_started is not None:
                remove_started()
                remove_started = None

        if hass.is_running:
            started()
        else:
            remove_started = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)
            entry.async_on_unload(cancel_startup)
    sync_state['sync'] = sync
    sync_state['rate_recovery'] = rates_recovery
    sync_state['ev_downloads'] = ev_downloads
    sync_state['status_monitor'] = status_monitor
    sync_state['grid_summary'] = grid_summary
    hass.data.setdefault(_SYNC_RUNTIME, {})[entry.entry_id] = sync_state
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])
    notifications = EVHistoryNotifications(hass, entry.entry_id, status_monitor)
    sync_state['ev_notifications'] = notifications
    await notifications.async_start()
    entry.async_on_unload(notifications.async_stop)
    return True

async def async_unload_entry(hass,entry):
    if not await hass.config_entries.async_unload_platforms(entry, [Platform.SENSOR]):
        return False
    runtime = hass.data.get(_SYNC_RUNTIME, {}).pop(entry.entry_id, None)
    if runtime:
        runtime['stopped'] = True
        runtime['grid_summary'].async_stop()
        await runtime['grid_summary'].async_wait()
        runtime['ev_notifications'].async_stop()
        runtime['rate_recovery'].stopped = True
        await runtime['ev_downloads'].async_close()
        await runtime['downloads'].async_close()
        async with runtime['lock']:
            pass
    await async_unload_portal(hass, entry)
    hass.services.async_remove(DOMAIN,'sync')
    hass.services.async_remove(DOMAIN,'configure_grid_summary')
    hass.services.async_remove(DOMAIN,'download_history')
    hass.services.async_remove(DOMAIN,'recover_rates')
    hass.services.async_remove(DOMAIN,'recover_intelligent_rates')
    hass.services.async_remove(DOMAIN,'import_octopus_ev_history')
    hass.services.async_remove(DOMAIN,'download_octopus_ev_history')
    hass.services.async_remove(DOMAIN,'correct_cached_zeros')
    return True

async def async_remove_entry(hass, entry):
    await async_remove_portal(hass, entry)
