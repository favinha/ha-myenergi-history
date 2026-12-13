"""Bounded, read-only EV estimates using the existing Octopus client's auth.

No credentials, sessions or tokens are accessed. The optional upstream debugging
method is a compatibility seam, not a supported supplier export API contract.
"""
import asyncio
import copy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from zoneinfo import ZoneInfo

from .octopus_csv import merge_export
from .rate_recovery import aware, select_meter

UTC = timezone.utc
UK = ZoneInfo('Europe/London')
HALF = timedelta(minutes=30)
STATE = 'octopus_ev_downloads'
NORMALIZER_REVISION = 'csv_mixed_ev_v1'
LOW = ('EV Low Rate', 'CONSUMPTION_CHARGE_EV_DEVICE_OFF_PEAK_', 'OFF_PEAK_EV')
PEAK = ('EV Standard Rate', 'CONSUMPTION_CHARGE_EV_DEVICE_PEAK_', 'PEAK_EV')
FIELDS = '''edges { node { unit ... on IntervalMeasurementType {
  __typename startAt endAt durationInSeconds
} metaData { statistics { label type value costInclTax {
  estimatedAmount costCurrency pricePerUnit { amount }
} } } } } pageInfo { hasNextPage }'''
QUERY = '''query MyenergiEVHistory($accountNumber: String!, $startAt: DateTime!,
  $endAt: DateTime!, $utilityFilters: [UtilityFiltersInput!],
  $modelledUtilityFilters: [UtilityFiltersInput!]) {
  account(accountNumber: $accountNumber) { properties {
    id electricityMeterPoints { mpan }
    measurements(first:100, startAt:$startAt, endAt:$endAt,
      timezone:"Europe/London", utilityFilters:$utilityFilters) { %s }
    modelledMeasurements: measurements(first:100, startAt:$startAt, endAt:$endAt,
      timezone:"Europe/London", utilityFilters:$modelledUtilityFilters) { %s }
  } }
}''' % (FIELDS, FIELDS)


class EVHistoryError(Exception):
    """Only static, redacted messages may escape this boundary."""


class EVHistoryNotReady(EVHistoryError):
    """A valid response has not supplied every interval of the requested day."""


def bounds(day):
    return (datetime.combine(day, time.min, UK).astimezone(UTC),
            datetime.combine(day + timedelta(days=1), time.min, UK).astimezone(UTC))


def binding(hass, entity, ledger):
    client, _, _ = select_meter(hass, entity)
    state = hass.states.get(entity)
    point, meter = state.attributes['mpan'], state.attributes['serial_number']
    accounts = [getattr(r.get('ACCOUNT'), 'account', None)
                for r in hass.data.get('octopus_energy', {}).values()
                if isinstance(r, dict) and r.get('CLIENT') is client]
    accounts = [a for a in accounts if a and any(p.get('mpan') == point
                for p in a.get('electricity_meter_points', []))]
    chargers = {k.split('|')[0] for k in ledger.get('energy', {})}
    if len(accounts) != 1 or not isinstance(accounts[0].get('id'), str) or not accounts[0]['id'] or len(chargers) != 1:
        raise EVHistoryError('EV history requires one configured import account and one cached charger')
    if not callable(getattr(client, 'async_run_graphql_query', None)):
        raise EVHistoryError('The installed Octopus client does not support the EV history query')
    account, charger = accounts[0]['id'], next(iter(chargers))
    digest = hashlib.sha256(json.dumps([account, point, meter, charger]).encode()).hexdigest()
    return client, account, point, charger, digest


def _decimal(value):
    if isinstance(value, bool) or value is None:
        raise ValueError
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError
    return number


def _ev_row(node):
    if node['unit'] != 'kwh' or node['__typename'] != 'IntervalMeasurementType' or node['durationInSeconds'] != 1800:
        raise ValueError
    stats = node['metaData']['statistics']
    groups = [[s for s in stats if isinstance(s.get('label'), str) and s['label'].startswith(prefix)]
              for prefix in (LOW, PEAK)]
    if any(len(items) != 1 for items in groups):
        raise ValueError
    values = []
    for (item,) in groups:
        cost = item['costInclTax']
        if item['type'] != 'CONSUMPTION_COST' or cost['costCurrency'] != 'GBP':
            raise ValueError
        energy, money, price = (_decimal(v) for v in (item['value'], cost['estimatedAmount'], cost['pricePerUnit']['amount']))
        if energy < 0 or (not energy and money) or abs(energy * price - money) > Decimal('.0005'):
            raise ValueError
        values.append((energy, money / 100, price / 100))
    active = [v for v in values if v[0] > 0]
    if len(active) > 1:
        # The supplier's Home & EV CSV selects the off-peak allocation when its
        # cost is nonzero, otherwise the peak allocation. Both groups above must
        # validate, including the unselected group. Do not invent a blended rate.
        selected = next((v for v in values if v[1] != 0), None)
        if selected is None:
            raise ValueError  # Two positive, zero-cost allocations remain ambiguous.
    else:
        selected = active[0] if active else (Decimal(0), Decimal(0), None)
    energy, cost, price = selected
    result = {'consumption_kwh': float(energy), 'cost_gbp': float(cost),
              'gbp_per_kwh': float(price) if price is not None else None}
    if any(v is not None and not math.isfinite(v) for v in result.values()):
        raise ValueError
    return result


def normalize(response, point, day):
    """One complete UK day; modelled statistics replace raw, as in the portal.

    The padded window contains at most 98 half-hours, below the 100-row limit.
    Unexpected pagination is rejected, never silently treated as a full export.
    """
    try:
        if not isinstance(response, dict) or response.get('errors'):
            raise ValueError
        properties = response['data']['account']['properties']
        matches = [p for p in properties if any(m.get('mpan') == point for m in p['electricityMeterPoints'])]
        if len(matches) != 1:
            raise ValueError
        prop = matches[0]
        start, end = bounds(day)
        streams = []
        for name in ('measurements', 'modelledMeasurements'):
            connection = prop[name]
            if connection['pageInfo']['hasNextPage'] is not False or len(connection['edges']) > 100:
                raise ValueError
            nodes = {}
            for edge in connection['edges']:
                node = edge['node']
                a, b = aware(node['startAt']), aware(node['endAt'])
                if a < start or b > end:
                    continue
                if a.minute not in (0, 30) or a.second or a.microsecond or b - a != HALF:
                    raise ValueError
                if a in nodes and nodes[a] != node:
                    raise ValueError
                nodes[a] = node
            streams.append(nodes)
        raw, modelled = streams
        expected = {start + i * HALF for i in range(int((end - start) / HALF))}
        if set(raw) != expected or not set(modelled).issubset(expected):
            raise EVHistoryNotReady('Completed EV day is not available yet')
        result = {}
        for at in sorted(expected):
            node = raw[at]
            extra = modelled.get(at)
            if extra and extra.get('metaData', {}).get('statistics'):
                node = extra
            result[at.isoformat()] = _ev_row(node)
        digest = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        return result, digest
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, AttributeError):
        raise EVHistoryError('EV history is incomplete, unsupported or invalid; existing estimates retained') from None


def next_day(ledger, now):
    """Fill missing days up to 90 days back; refresh the last 14 for revisions."""
    if not ledger.get('energy'):
        return None
    today = now.astimezone(UK).date()
    first = max(min(aware(k.split('|')[1]).astimezone(UK).date() for k in ledger['energy']), today - timedelta(days=90))
    serials = {k.split('|')[0] for k in ledger['energy']}
    records = {aware(k.split('|')[1]) for k in ledger.get('octopus_ev_records', {}) if k.split('|')[0] in serials}
    checks = ledger.get(STATE, {}).get('days', {})
    jobs = []
    for i in range((today - first).days):
        day = first + timedelta(days=i)
        age = (today - day).days
        a, b = bounds(day)
        complete = all(a + n * HALF in records for n in range(int((b - a) / HALF)))
        check = checks.get(day.isoformat(), {})
        if (complete and age > 14) or check.get('retry_after', 0) > now.timestamp():
            continue
        # New days get priority; other due days rotate by oldest check.
        priority = 0 if age <= 3 else 1 if not complete else 2
        jobs.append((priority, check.get('checked_at', 0), -day.toordinal(), day))
    return min(jobs)[-1] if jobs else None


class EVHistoryDownloads:
    def __init__(self, hass, entity):
        self.hass, self.entity = hass, entity
        self.stopped = False
        self.active = None
        self.next_request = 0
        self.cached = None

    async def async_close(self):
        self.stopped = True
        if self.active and self.active is not asyncio.current_task():
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)

    async def async_prepare(self, ledger, now, *, day=None):
        now = now.astimezone(UK)
        candidate = copy.deepcopy(ledger)
        client, account, point, charger, scope = binding(self.hass, self.entity, ledger)
        state = candidate.setdefault(STATE, {})
        if state.get('binding_sha256', scope) != scope:
            raise EVHistoryError('Octopus import meter changed; automatic EV history is paused')
        today = now.astimezone(UK).date()
        day = date.fromisoformat(day) if isinstance(day, str) else day or next_day(ledger, now)
        if day is None:
            return candidate, {'status': 'up_to_date', 'changed_records': 0}
        first = max(min(aware(k.split('|')[1]).astimezone(UK).date() for k in ledger['energy']), today - timedelta(days=90))
        if not first <= day < today:
            raise EVHistoryError('Choose a completed UK day within the cached 90-day history')
        report = {'day': day.isoformat(), 'changed_records': 0, 'source_half_hours': 0}
        if self.stopped:
            raise asyncio.CancelledError
        cache = self.cached
        if cache and cache[:2] == (scope, day) and 0 <= now.timestamp() - cache[2] < 300:
            records, digest = cache[3:]
            state.setdefault('last_attempt', datetime.fromtimestamp(cache[2], UK).isoformat())
        else:
            retry_after = state.get('retry_after', 0)
            if state.get('status') == 'failed' and state.get('normalizer_revision') != NORMALIZER_REVISION:
                # Retry an old parser rejection once with the corrected parser,
                # retaining the minimum request spacing and transport backoff.
                try:
                    retry_after = min(retry_after, aware(state['last_attempt']).timestamp() + 61)
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    pass
            if now.timestamp() < max(self.next_request, retry_after):
                return candidate, {**report, 'status': 'retry_later'}
            # Follow the portal's noon padding; discounts may depend on adjacent readings.
            start = datetime.combine(day - timedelta(days=1), time(12), UK)
            end = datetime.combine(day + timedelta(days=1), time(12), UK) - timedelta(milliseconds=1)
            filters = {'readingFrequencyType': 'RAW_INTERVAL', 'readingDirection': 'CONSUMPTION', 'marketSupplyPointId': point}
            variables = {'accountNumber': account, 'startAt': start.isoformat(), 'endAt': end.isoformat(),
                         'utilityFilters': [{'electricityFilters': filters}],
                         'modelledUtilityFilters': [{'electricityFilters': {**filters, 'modelledSubMeterReadings': True}}]}
            self.next_request = now.timestamp() + 61
            state.update(binding_sha256=scope, last_attempt=now.isoformat(), retry_after=self.next_request,
                         normalizer_revision=NORMALIZER_REVISION)
            self.active = asyncio.current_task()
            try:
                async with asyncio.timeout(45):
                    response = await client.async_run_graphql_query(QUERY, variables, target='kraken')
                records, digest = normalize(response, point, day)
            except asyncio.CancelledError:
                raise
            except EVHistoryNotReady:
                state.setdefault('days', {})[day.isoformat()] = {'checked_at': now.timestamp(), 'retry_after': now.timestamp() + 21600, 'complete': False}
                state['status'] = 'pending'
                return candidate, {**report, 'status': 'pending'}
            except EVHistoryError:
                state.update(status='failed', retry_after=now.timestamp() + 3600)
                return candidate, {**report, 'status': 'failed'}
            except Exception:
                state.update(status='deferred', retry_after=now.timestamp() + 3600)
                return candidate, {**report, 'status': 'deferred'}
            finally:
                self.active = None
            self.cached = (scope, day, now.timestamp(), records, digest)
        candidate, changed = merge_export(candidate, charger, records, digest, now, source='octopus_home_ev_query_estimate')
        state = candidate[STATE]
        delay = 21600 if (today - day).days <= 3 else 86400
        state.setdefault('days', {})[day.isoformat()] = {'checked_at': now.timestamp(), 'retry_after': now.timestamp() + delay, 'complete': True}
        state.update(binding_sha256=scope, status='complete', last_success=now.isoformat(),
                     normalizer_revision=NORMALIZER_REVISION,
                     last_completed_day=max(day.isoformat(), state.get('last_completed_day', day.isoformat())),
                     retry_after=max(state.get('retry_after', 0), self.next_request))
        # Bound retry bookkeeping independently of provenance retained with the prices.
        state['days'] = {k: v for k, v in state['days'].items() if k >= (today - timedelta(days=90)).isoformat()}
        return candidate, {**report, 'status': 'downloaded', 'changed_records': changed,
                           'source_sha256': digest, 'source_half_hours': len(records)}
