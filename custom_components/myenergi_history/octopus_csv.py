"""Supplier home/EV CSV estimates, scoped to one charger and kept out of energy.

The source explicitly calls its costs estimates. A zero-consumption EV row often
contains a default cheap rate; that rate is never used to reprice Zappi energy.
"""
import copy
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import io
import math

UTC = timezone.utc
HALF = timedelta(minutes=30)
HOUR = timedelta(hours=1)
HEADERS = ('Home Consumption (kWh)', 'Estimated Home Cost Inc. Tax (p) if applicable',
           'Home Unit Rate Inc. Tax (p) if applicable', 'EV Consumption (kWh)',
           'Estimated EV Cost Inc. Tax (p) if applicable', 'EV Unit Rate Inc. Tax (p) if applicable', 'Start', 'End')


def _stamp(value):
    value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('CSV timestamps require an explicit timezone')
    return value.astimezone(UTC)


def parse_export(data, cutoff):
    """Validate the entire file before returning any normalized records."""
    if not data or len(data) > 5 * 1024 * 1024:
        raise ValueError('Choose a nonempty CSV smaller than 5 MiB')
    reader = csv.DictReader(io.StringIO(data.decode('utf-8-sig')), skipinitialspace=True)
    if tuple(reader.fieldnames or ()) != HEADERS:
        raise ValueError('Expected the Octopus home and EV export columns')
    records = {}
    try:
        for index, row in enumerate(reader):
            if index >= 20000 or len(row) != 8 or None in row or any(value is None for value in row.values()):
                raise ValueError
            a, b = (_stamp(row[k].strip()) for k in ('Start', 'End'))
            if a.minute not in (0, 30) or a.second or a.microsecond or b - a != HALF or b > cutoff:
                raise ValueError
            values = [Decimal(row[key].strip()) for key in HEADERS[:6]]
            if any(not value.is_finite() or not math.isfinite(float(value)) for value in values):
                raise ValueError
            for energy, cost, rate in (values[:3], values[3:]):
                if energy < 0 or (energy == 0 and cost != 0) or abs(energy * rate - cost) > Decimal('.0005'):
                    raise ValueError
            energy, cost, price = values[3:]
            item = {'consumption_kwh': float(energy), 'cost_gbp': float(cost / 100),
                    'gbp_per_kwh': float(price / 100) if energy > 0 else None}
            key = a.isoformat()
            if key in records and records[key] != item:
                raise ValueError
            records[key] = item
        if not records:
            raise ValueError
        starts = sorted(_stamp(key) for key in records)
        if any(b - a != HALF for a, b in zip(starts, starts[1:])):
            raise ValueError
        # Whole UTC hours are required by HA's hourly external statistics API.
        if starts[0].minute or (starts[-1] + HALF).minute:
            raise ValueError
    except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError, csv.Error):
        raise ValueError('Invalid, conflicting, incomplete or unfinished home/EV CSV intervals') from None
    return records, hashlib.sha256(data).hexdigest()


def merge_export(ledger, serial, records, digest, now, *, source='octopus_home_ev_csv_estimate'):
    candidate = copy.deepcopy(ledger)
    target = candidate.setdefault('octopus_ev_records', {})
    changed = 0
    for stamp, row in records.items():
        key = serial + '|' + stamp
        item = {**row, 'source_sha256': digest}
        if target.get(key) != item:
            target[key] = item
            changed += 1
    candidate.setdefault('octopus_ev_imports', {}).setdefault(digest, {
        'source': source, 'imported_at': now.isoformat(),
        'rows': len(records), 'first_start': min(records), 'last_start': max(records),
    })
    return candidate, changed


def charger_rates(ledger, allow_adjusted):
    if not allow_adjusted:
        return {}
    manual = ledger.get('manual_rates', {})
    return {key: row['gbp_per_kwh'] for key, row in ledger.get('octopus_ev_records', {}).items()
            if row['consumption_kwh'] > 0 and row['gbp_per_kwh'] is not None and key.split('|')[1] not in manual}


def supplier_statistics(ledger):
    """Aggregate the supplier's own estimated EV costs to hourly cumulative GBP."""
    groups = {}
    for key, row in ledger.get('octopus_ev_records', {}).items():
        serial, at = key.split('|')
        groups.setdefault(serial, {})[_stamp(at)] = row['cost_gbp']
    result = {}
    for serial, points in groups.items():
        starts = sorted(points)
        if starts[0].minute or (starts[-1] + HALF).minute or any(b - a != HALF for a, b in zip(starts, starts[1:])):
            result[serial] = None  # A missing interval never becomes free charging.
            continue
        total = 0.0
        rows = [{'start': starts[0] - HOUR, 'sum': total}]
        for at in starts[::2]:
            total += points[at] + points[at + HALF]
            rows.append({'start': at, 'sum': total})
        result[serial] = rows
    return result


def coverage(energy, prices):
    matched, unmatched, allocated = 0, 0, 0.0
    for key, value in energy.items():
        if not value:
            continue
        serial, at = key.split('|')
        start = _stamp(at)
        for slot in (start, start + HALF):
            if serial + '|' + slot.isoformat() in prices:
                matched += 1
                allocated += value / 2
            else:
                unmatched += 1
    return {'matched_zappi_half_hours': matched, 'unmatched_zappi_half_hours': unmatched,
            'zappi_kwh_using_ev_prices': round(allocated, 6)}
