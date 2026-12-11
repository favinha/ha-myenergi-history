"""Local-only EV download health, without exposing account or meter identifiers."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from homeassistant.helpers.storage import Store

UTC = timezone.utc
UK = ZoneInfo('Europe/London')
STATES = ('up_to_date', 'waiting_for_supplier', 'stale', 'failed', 'disabled')
MESSAGES = {
    'up_to_date': 'Recent completed history is available.',
    'waiting_for_supplier': 'Waiting for Octopus to publish complete data. Previous history is kept.',
    'disabled': 'Automatic Octopus EV downloads are disabled.',
    'history_old': 'Downloaded history is more than three UK days behind.',
    'check_overdue': 'No successful download check for over 24 hours.',
    'connection': 'The Octopus download failed. Check its existing connection; previous history is kept.',
    'configuration': 'The automatic check failed. Check the selected Octopus import meter and integration logs.',
    'invalid_response': 'Octopus returned unsupported or invalid data. Previous history is kept.',
    'storage': 'Download status could not be read or saved. Check Home Assistant storage.',
}


def _stamp(value, now):
    try:
        at = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if at.tzinfo is None or at > now + timedelta(minutes=5):
            return None
        return at.astimezone(UTC)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def latest_complete_day(ledger, now):
    chargers = {k.split('|')[0] for k in ledger.get('energy', {})}
    if len(chargers) != 1:
        return None
    charger = next(iter(chargers))
    groups = {}
    for key, row in ledger.get('octopus_ev_records', {}).items():
        if not isinstance(row, dict) or key.split('|')[0] != charger or '|' not in key:
            continue
        at = _stamp(key.split('|', 1)[1], now)
        if at is None or at.minute not in (0, 30) or at.second or at.microsecond:
            continue
        day = at.astimezone(UK).date()
        if day < now.astimezone(UK).date():
            groups.setdefault(day, set()).add(at)
    for day in sorted(groups, reverse=True):
        start = datetime.combine(day, datetime.min.time(), UK).astimezone(UTC)
        end = datetime.combine(day + timedelta(days=1), datetime.min.time(), UK).astimezone(UTC)
        expected = {start + i * timedelta(minutes=30) for i in range(int((end-start).total_seconds()/1800))}
        if groups[day] == expected:
            return day
    return None


def snapshot(ledger, health, enabled, now):
    """Evaluate time-based warnings even when the downloader stops emitting updates."""
    now = now.astimezone(UTC)
    source = ledger.get('octopus_ev_downloads', {})
    latest = latest_complete_day(ledger, now)
    lag = (now.astimezone(UK).date() - latest).days if latest else None
    success = _stamp(source.get('last_success'), now)
    attempt = _stamp(source.get('last_attempt'), now)
    failure_at = _stamp(health.get('failure_at'), now)
    since = _stamp(health.get('enabled_since'), now)
    overdue = now - (success or since or now) > timedelta(hours=24)
    old = lag > 3 if lag is not None else False
    stale = enabled and (old or overdue)
    reason = health.get('active_failure')
    if reason not in ('configuration', 'storage'):
        reason = ('connection' if source.get('status') == 'deferred' else
                  'invalid_response' if source.get('status') == 'failed' else None)
    failed = enabled and reason is not None
    pending = source.get('status') == 'pending'
    state = ('disabled' if not enabled else 'failed' if failed else 'stale' if stale else
             'waiting_for_supplier' if pending or success is None or latest is None else 'up_to_date')
    why = reason if failed else 'history_old' if stale and old else 'check_overdue' if stale else state
    checked = max((v for v in (attempt, failure_at) if v is not None), default=None)
    return {'state': state, 'latest_complete_day': latest.isoformat() if latest else None,
            'last_attempt': checked.isoformat() if checked else None,
            'last_success': success.isoformat() if success else None,
            'history_lag_days': lag, 'failed': failed, 'stale': bool(stale),
            'automatic_downloads': enabled, 'message': MESSAGES[why],
            'stale_after_days': 3, 'check_overdue_after_hours': 24}


class EVStatusMonitor:
    def __init__(self, hass, entry_id, ledger_store, enabled):
        self.store = Store(hass, 1, 'myenergi_history.ev_status.' + entry_id)
        self.ledger_store, self.enabled = ledger_store, bool(enabled)
        self.health = {}
        self.storage_error = False

    async def async_initialize(self):
        try:
            self.health = await self.store.async_load() or {}
            if self.enabled and not self.health.get('was_enabled'):
                self.health.update(enabled_since=datetime.now(UTC).isoformat(), active_failure=None)
            self.health['was_enabled'] = self.enabled
            await self.store.async_save(self.health)
        except Exception:
            self.storage_error = True

    async def async_failure(self):
        self.health.update(active_failure='configuration', failure_at=datetime.now(UTC).isoformat())
        await self._save()

    async def async_result(self):
        if self.health.get('active_failure') or self.storage_error:
            self.health['active_failure'] = None
            await self._save()

    async def _save(self):
        try:
            await self.store.async_save(self.health)
            self.storage_error = False
        except Exception:
            self.storage_error = True

    async def async_snapshot(self, now):
        try:
            ledger = await self.ledger_store.async_load() or {}
            result = snapshot(ledger, self.health, self.enabled, now)
        except Exception:
            result = snapshot({}, self.health, self.enabled, now)
            result.update(state='failed' if self.enabled else 'disabled', failed=self.enabled,
                          stale=self.enabled, message=MESSAGES['storage'])
        if self.storage_error and self.enabled:
            result.update(state='failed', failed=True, message=MESSAGES['storage'])
        return result
