"""Pure CSV processing; timestamps are UK local unless explicitly offset."""
import csv
import math
from io import StringIO
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
UK = ZoneInfo('Europe/London')
HOUR = timedelta(hours=1)

class AmbiguousLocalTimeError(ValueError):
    """A local CSV timestamp cannot identify one UTC instant."""

def local_timestamp(value):
    naive = datetime.strptime(value, '%m/%d/%Y %H:%M')
    a, b = (naive.replace(tzinfo=UK, fold=f).astimezone(UTC) for f in (0, 1))
    if a != b:
        raise AmbiguousLocalTimeError('Ambiguous or nonexistent UK clock-change timestamp; export with offsets required')
    return a

def number(value):
    n = float(value)
    if not math.isfinite(n) or n < 0:
        raise ValueError('Invalid nonnegative energy value')
    return n

def read_usage(path, cutoff, *, timestamp_zone='Europe/London'):
    if timestamp_zone not in ('UTC', 'Europe/London'):
        raise ValueError('Unsupported usage CSV timestamp zone')
    result = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        columns = [c for c in reader.fieldnames or [] if c.startswith('My home-') and c.endswith(' (kW)')]
        if not columns:
            raise ValueError('No recognised Zappi columns')
        for row in reader:
            t = (datetime.strptime(row['Timestamp'], '%m/%d/%Y %H:%M').replace(tzinfo=UTC)
                 if timestamp_zone == 'UTC' else local_timestamp(row['Timestamp']))
            if t.minute or t.second:
                raise ValueError('Expected hourly rows')
            if t + HOUR > cutoff:
                continue
            for col in columns:
                serial = col.removeprefix('My home-').removesuffix(' (kW)')
                if not serial.isdigit():
                    raise ValueError('Invalid serial')
                key = f'{serial}|{t.isoformat()}'
                val = number(row[col])
                if key in result and result[key] != val:
                    raise ValueError('Conflicting duplicate row')
                result[key] = val
    return result

def read_rates(path):
    rates = {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            t = datetime.fromisoformat(row['start'])
            if t.tzinfo is None or t.minute not in (0, 30) or t.second or t.microsecond:
                raise ValueError('Rates require offset-aware half-hour timestamps')
            rate = float(row['gbp_per_kwh'])
            if not math.isfinite(rate):
                raise ValueError('Invalid rate')
            key = t.astimezone(UTC).isoformat()
            if key in rates and rates[key] != rate:
                raise ValueError('Conflicting rates')
            rates[key] = rate
    return rates

def statistics(ledger, rates, baseline_markers=None, charger_rates=None):
    groups = {}
    for key, kwh in ledger.items():
        serial, ts = key.split('|')
        groups.setdefault(serial, []).append((datetime.fromisoformat(ts), kwh))
    output = {}
    for serial, rows in groups.items():
        energy, cost, total, money = [], [], 0.0, 0.0
        rows.sort()
        # Baseline prevents the first measured interval disappearing from differences.
        baseline = rows[0][0] - HOUR
        points = dict(rows)
        for value in (baseline_markers or {}).get(serial, []):
            stamp = datetime.fromisoformat(value)
            if baseline < stamp <= rows[-1][0] and stamp not in points:
                points[stamp] = 0.0  # Retained counter anchor, not a new energy measurement.
        rows = sorted(points.items())
        energy.append({'start': baseline, 'sum': 0.0})
        cost.append({'start': baseline, 'sum': 0.0})
        complete = True
        for t, kwh in rows:
            total += kwh
            energy.append({'start': t, 'sum': total})
            a = (charger_rates or {}).get(serial + '|' + t.isoformat(), rates.get(t.isoformat()))
            second = (t + timedelta(minutes=30)).isoformat()
            b = (charger_rates or {}).get(serial + '|' + second, rates.get(second))
            if kwh and (a is None or b is None):
                complete = False
            if complete:
                money += kwh * ((a or 0) + (b or 0)) / 2
                cost.append({'start': t, 'sum': money})
        output[serial] = (energy, cost if complete else None)
    return output


def read_sessions(path, cutoff):
    """Store only completed sessions; identity is charger + plugged timestamp."""
    with open(path, encoding='utf-8-sig', newline='') as f:
        return _session_rows(csv.DictReader(f), cutoff)


def parse_sessions_csv(text, cutoff):
    """Parse a decoded portal CSV in memory using the existing ledger identity."""
    return _session_rows(csv.DictReader(StringIO(text.lstrip("\ufeff"))), cutoff)


def parse_sessions_csv_with_gaps(text, cutoff):
    """Remote sessions can report ambiguous rows without guessing their time."""
    if not text.strip('\ufeff \t\r\n'):
        return {}, 0  # The observed API returns a JSON empty string when no sessions exist.
    ambiguous = []
    rows = _session_rows(csv.DictReader(StringIO(text.lstrip("\ufeff"))), cutoff, ambiguous=ambiguous)
    return rows, len(ambiguous)


def _session_rows(reader, cutoff, *, ambiguous=None):
    result = {}
    required = {'Zappi Serial', 'Charge Delivered (kWh)', 'Green Energy Delivered (kWh)'}
    for prefix in ('Plugged', 'Unplugged', 'Charge Start', 'Charge Stop'):
        required.update({prefix+' Date', prefix+' Time'})
    if not required.issubset(reader.fieldnames or []):
        raise ValueError('Unrecognised charging session format')
    for row in reader:
        serial = row['Zappi Serial'].strip()
        if not serial.isdigit():
            raise ValueError('Invalid Zappi serial')
        def ts(prefix):
            return local_timestamp(row[prefix+' Date']+' '+row[prefix+' Time'])
        if not row['Unplugged Date'] or not row['Unplugged Time']:
            continue
        try:
            plugged, unplugged = ts('Plugged'), ts('Unplugged')
            if unplugged > cutoff:
                continue
            delivered = number(row['Charge Delivered (kWh)'])
            green = number(row['Green Energy Delivered (kWh)'])
            if delivered == 0 and not row['Charge Start Date']:
                start = stop = plugged
            else:
                start, stop = ts('Charge Start'), ts('Charge Stop')
        except AmbiguousLocalTimeError:
            if ambiguous is None:
                raise
            ambiguous.append(True)
            continue
        if not plugged <= start <= stop <= unplugged or green > delivered:
            raise ValueError('Invalid charging session bounds or energy')
        key = f'{serial}|{plugged.isoformat()}'
        item = {'serial':serial,'plugged':plugged.isoformat(), 'unplugged':unplugged.isoformat(),
                'start':start.isoformat(),'stop':stop.isoformat(),'delivered_kwh':delivered,'green_kwh':green}
        if key in result and result[key] != item:
            raise ValueError('Conflicting session identity')
        result[key] = item
    return result


def reconcile(ledger, sessions, cutoff):
    """Compare completed charge windows against hourly device use, never add them.

    Boundary hours assume uniform power, so the comparison is approximate.
    Missing hours are flagged rather than silently treated as zero.
    """
    results = {}
    for key, session in sessions.items():
        start, stop = (datetime.fromisoformat(session[x]) for x in ('start','stop'))
        if stop > cutoff:
            continue
        t = start.replace(minute=0, second=0, microsecond=0)
        total, missing = 0.0, 0
        while t < stop:
            overlap = (min(stop,t+HOUR)-max(start,t)).total_seconds()/3600
            row = ledger.get(f"{session['serial']}|{t.isoformat()}")
            if row is None:
                missing += 1
            else:
                total += row*overlap
            t += HOUR
        results[key] = {'usage_kwh':None if missing else round(total,6), 'missing_hours':missing,
                        'difference_kwh':None if missing else round(total-session['delivered_kwh'],6)}
    return results


def sync_window(now, last_success=None):
    """Dates for a future remote exporter; end exclusive, UK local dates."""
    today = now.astimezone(UK).date()
    start = today - timedelta(days=90 if last_success is None else 7)
    if last_success is not None:
        start = min(start, last_success.astimezone(UK).date()-timedelta(days=7))
    return start, today


def event_rates(items, cutoff, allow_adjusted=False):
    """Read Octopus HA rate attributes in GBP, accepting only complete half hours."""
    result = {}
    for row in items:
        if row.get('is_capped') or (row.get('is_intelligent_adjusted') and not allow_adjusted):
            continue
        a,b = (datetime.fromisoformat(str(row[k]).replace('Z','+00:00')) for k in ('start','end'))
        if a.tzinfo is None or b.tzinfo is None:
            raise ValueError('Rate timestamps require timezone')
        a,b = a.astimezone(UTC),b.astimezone(UTC)
        if a.minute not in (0,30) or a.second or a.microsecond or b-a != timedelta(minutes=30):
            raise ValueError('Expected half-hour tariff data')
        if b > cutoff:
            continue
        rate = float(row['value_inc_vat'])
        if not math.isfinite(rate):
            raise ValueError('Invalid rate')
        k = a.isoformat()
        if k in result and result[k] != rate:
            raise ValueError('Conflicting rate values')
        result[k] = rate
    return result


def merge_rate_snapshot(base, adjusted, items, cutoff, *, fill_only=False):
    """Merge one validated event snapshot; a slot has one provenance."""
    standard = event_rates(items, cutoff)
    discounted = event_rates([r for r in items if r.get('is_intelligent_adjusted')], cutoff, True)
    if standard.keys() & discounted.keys():
        raise ValueError('Conflicting rate provenance')
    for source, target, other in ((standard, base, adjusted), (discounted, adjusted, base)):
        for key, rate in source.items():
            if fill_only and (key in target or key in other):
                continue
            other.pop(key, None)
            target[key] = rate


def missing_rate_slots(ledger, rates, charger_rates=None):
    """Count distinct uncovered half-hour slots with nonzero charger usage."""
    missing = set()
    for key, kwh in ledger.items():
        if not kwh:
            continue
        t = datetime.fromisoformat(key.split('|', 1)[1])
        for slot in (t, t + timedelta(minutes=30)):
            if slot.isoformat() not in rates and key.split('|', 1)[0] + '|' + slot.isoformat() not in (charger_rates or {}):
                missing.add(slot.isoformat())
    return len(missing)
