"""Bounded, restartable portal downloads into a private normalized history cache."""
import asyncio
import copy
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

from homeassistant.helpers.storage import Store

from .core import parse_sessions_csv_with_gaps
from .history import completed_cutoff, first_day, parse_hourly
from .portal import PortalError, PortalRateLimitError

UTC = timezone.utc
DAY = timedelta(days=1)
MAX_DAYS_PER_RUN = 7
MAX_CALLS_PER_RUN = 32


def _date(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() != timedelta(0):
        raise ValueError
    return result


class DownloadStore:
    """Read back actual disk checkpoints, since HA can swallow save errors."""
    def __init__(self, hass):
        self.hass = hass
        self.key = 'myenergi_history.downloads'
        self.path = Path(hass.config.path('.storage', self.key))
        self.store = Store(hass, 1, self.key, private=True, atomic_writes=True)

    def _read(self):
        if not self.path.exists():
            return None
        document = json.loads(self.path.read_text(encoding='utf-8'))
        if document['version'] != 1 or document['key'] != self.key:
            raise ValueError
        data = document['data']
        if (not isinstance(data['account'], str) or not data['account']
                or any(not isinstance(data[key], dict) for key in ('energy', 'sessions', 'hubs'))
                or type(data.get('retry_after', 0)) not in (int, float)
                or not math.isfinite(data.get('retry_after', 0)) or data.get('retry_after', 0) < 0):
            raise ValueError
        for key, value in data['energy'].items():
            serial, stamp = key.split('|')
            t = _date(stamp)
            if (not serial.isdigit() or t.minute or t.second or t.microsecond
                    or type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError
        for key, session in data['sessions'].items():
            serial = session['serial']
            plugged, start, stop, unplugged = (_date(session[name]) for name in ('plugged', 'start', 'stop', 'unplugged'))
            delivered, green = session['delivered_kwh'], session['green_kwh']
            if (not isinstance(serial, str) or not serial.isdigit() or key != f'{serial}|{plugged.isoformat()}'
                    or not plugged <= start <= stop <= unplugged
                    or any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in (delivered, green))
                    or green > delivered):
                raise ValueError
        active = data.get('active_hubs', list(data['hubs']))
        if not isinstance(active, list) or any(key not in data['hubs'] for key in active):
            raise ValueError
        for key, hub in data['hubs'].items():
            if not isinstance(key, str) or not isinstance(hub, dict) or not isinstance(hub['serials'], list):
                raise ValueError
            if any(not isinstance(serial, str) or not serial.isdigit() for serial in hub['serials']):
                raise ValueError
            if hub.get('next_day'):
                day, start, cutoff = (_date(hub[name]) for name in ('next_day', 'start', 'cutoff'))
                if day.time() != datetime.min.time() or not start.replace(hour=0) <= day <= cutoff + DAY or start > cutoff:
                    raise ValueError
            elif 'last_success' in hub:
                _date(hub['last_success'])
            else:
                raise ValueError
            for stamp, gap in hub.get('gaps', {}).items():
                _date(stamp)
                if any(type(gap[name]) is not int or gap[name] < 0 for name in ('hours', 'ambiguous_sessions')):
                    raise ValueError
        return data

    async def load(self):
        try:
            return await self.hass.async_add_executor_job(self._read)
        except Exception:
            raise PortalError('Unable to read downloaded history cache') from None

    async def save(self, data):
        try:
            task = self.hass.async_create_task(self.store.async_save(copy.deepcopy(data)), 'Save portal history checkpoint')
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            if await self.hass.async_add_executor_job(self._read) != data:
                raise OSError
        except Exception:
            raise PortalError('Unable to save downloaded history checkpoint') from None


class HistoryDownloads:
    def __init__(self, hass, runtime, *, store=None, sleep=asyncio.sleep):
        self.hass = hass
        self.runtime = runtime
        self.store = store if store is not None else DownloadStore(hass)
        self.sleep = sleep
        self.lock = asyncio.Lock()
        self.stopped = False

    async def async_cached(self):
        async with self.lock:
            state = await self.store.load()
            if state is None or (self.runtime is not None and state['account'] != self.runtime.subject):
                return {}, {}
            return state['energy'], state['sessions']

    async def async_due(self, now, *, pending_only=False):
        async with self.lock:
            if self.stopped or self.runtime is None:
                return False
            state = await self.store.load()
            if state is None or state['account'] != self.runtime.subject:
                return True
            if state.get('retry_after', 0) > now.timestamp():
                return False
            if state.get('retry_after', 0) > 0:
                return True  # Also retry discovery failures that happened before a job existed.
            cutoff = completed_cutoff(now)
            active = [state['hubs'][key] for key in state.get('active_hubs', state['hubs'])]
            return not active or any(hub.get('next_day') or (not pending_only and _date(hub['last_success']) < cutoff)
                                     for hub in active)

    async def _call(self, function, *args):
        await self.sleep(1)  # Undocumented service: at most one request per second.
        if self.stopped:
            raise asyncio.CancelledError
        return await function(*args)

    async def async_pull(self, now, *, full_backfill=False, max_days=MAX_DAYS_PER_RUN):
        """Checkpoint each UTC day; rerun overlapping requests without adding twice."""
        if self.lock.locked():
            return {'status': 'busy', 'processed_days': 0}
        async with self.lock:
            if self.stopped:
                raise asyncio.CancelledError
            if self.runtime is None:
                raise PortalError('Connect the myenergi portal before downloading history')
            state = await self.store.load()
            if state is None or state['account'] != self.runtime.subject:
                state = {'account': self.runtime.subject, 'energy': {}, 'sessions': {}, 'hubs': {}, 'retry_after': 0}
            if state.get('retry_after', 0) > now.timestamp():
                return {'status': 'retry_later', 'processed_days': 0,
                        'retry_in_seconds': math.ceil(state['retry_after'] - now.timestamp())}
            processed, downloaded, sessions_count, gaps = 0, 0, 0, 0
            try:
                hubs = await self._call(self.runtime.client.async_history_hubs)
                if not hubs:
                    raise PortalError('No supported owned Zappi devices were found')
                if any(len(hub.serials) >= MAX_CALLS_PER_RUN for hub in hubs):
                    raise PortalError('Too many chargers for one bounded history request')
                state['active_hubs'] = [hub.id for hub in hubs]
                cutoff = completed_cutoff(now)
                for hub in hubs:
                    saved = state['hubs'].setdefault(hub.id, {})
                    if saved.get('serials') != list(hub.serials):
                        saved.clear()
                        saved['serials'] = list(hub.serials)
                    if full_backfill:
                        saved.pop('next_day', None)
                        saved.pop('last_success', None)
                    if not saved.get('next_day'):
                        last = _date(saved['last_success']) if saved.get('last_success') else None
                        start = first_day(now, last)
                        saved.update(start=start.isoformat(), cutoff=cutoff.isoformat(),
                                     next_day=start.replace(hour=0, minute=0, second=0, microsecond=0).isoformat())
                    saved.setdefault('gaps', {})
                # Persist the plan before any history request. No token is stored here.
                await self.store.save(state)
                remaining_calls = MAX_CALLS_PER_RUN - 1
                while processed < max_days:
                    advanced = False
                    for hub in hubs:
                        saved = state['hubs'][hub.id]
                        if (not saved.get('next_day') or processed >= max_days
                                or remaining_calls < 1 + len(hub.serials)):
                            continue
                        day, bound = _date(saved['next_day']), _date(saved['cutoff'])
                        if day >= bound:
                            saved['last_success'] = saved['cutoff']
                            saved.pop('next_day', None)
                            continue
                        raw = await self._call(self.runtime.client.async_hourly_raw, hub.id, day)
                        remaining_calls -= 1
                        energy, missing = await self.hass.async_add_executor_job(
                            parse_hourly, raw, hub.serials, day, _date(saved['start']), bound)
                        session_rows, ambiguous = {}, 0
                        for serial in hub.serials:
                            # Padding protects session/date boundaries; identity deduplicates overlap.
                            text = await self._call(self.runtime.client.async_download_charge_logs,
                                                    serial, day - DAY, min(day + 2 * DAY, bound))
                            remaining_calls -= 1
                            rows, skipped = await self.hass.async_add_executor_job(parse_sessions_csv_with_gaps, text, bound)
                            if any(row['serial'] != serial for row in rows.values()):
                                raise PortalError('Unexpected charger in charging history export')
                            session_rows.update(rows)
                            ambiguous += skipped
                        state['energy'].update(energy)
                        state['sessions'].update(session_rows)
                        saved['gaps'][day.isoformat()] = {'hours': missing, 'ambiguous_sessions': ambiguous}
                        saved['next_day'] = (day + DAY).isoformat()
                        if day + DAY >= bound:
                            saved['last_success'] = saved['cutoff']
                            saved.pop('next_day', None)
                        state['retry_after'] = 0
                        await self.store.save(state)
                        processed += 1
                        downloaded += len(energy)
                        sessions_count += len(session_rows)
                        gaps += missing + ambiguous
                        advanced = True
                    if not advanced:
                        break
                await self.store.save(state)
                pending = any(state['hubs'][hub.id].get('next_day') for hub in hubs)
                remaining_days = sum(math.ceil((_date(state['hubs'][hub.id]['cutoff']) - _date(state['hubs'][hub.id]['next_day'])).total_seconds() / 86400)
                                     for hub in hubs if state['hubs'][hub.id].get('next_day'))
                coverage_complete = not any(gap['hours'] or gap['ambiguous_sessions']
                                            for hub in hubs for gap in state['hubs'][hub.id]['gaps'].values())
                return {'status': 'pending' if pending else 'complete', 'processed_days': processed,
                        'downloaded_hours': downloaded, 'session_observations': sessions_count, 'gap_observations': gaps,
                        'remaining_days': remaining_days, 'coverage_complete': coverage_complete,
                        'cached_hours': len(state['energy']), 'cached_sessions': len(state['sessions'])}
            except asyncio.CancelledError:
                raise
            except Exception as error:
                state['retry_after'] = now.timestamp() + (21600 if isinstance(error, PortalRateLimitError) else 3600)
                await self.store.save(state)
                if isinstance(error, PortalError):
                    raise
                raise PortalError('Unable to download historical portal data') from None

    async def async_close(self):
        self.stopped = True
        async with self.lock:
            pass
