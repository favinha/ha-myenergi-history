"""Read-only portal schemas and UTC energy normalization; no HA or filesystem IO."""
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from .core import UK
from .portal import PortalError

UTC = timezone.utc
HOUR = timedelta(hours=1)
ENERGY_FIELDS = ('h1d', 'h2d', 'h3d', 'h1b', 'h2b', 'h3b')


@dataclass(frozen=True)
class HistoryHub:
    id: str = field(repr=False)
    serials: tuple[str, ...] = field(repr=False)


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and all(ord(c) >= 32 for c in value)


def parse_products(result):
    """Match owned device IDs to their hubs; discard names, codes and profiles."""
    try:
        if result['status'] is not True:
            raise ValueError
        content = result['content']
        if not isinstance(content['hubs'], list) or not isinstance(content['devices'], list):
            raise ValueError
        devices, serials = {}, set()
        for wrapper in content['devices']:
            device = wrapper['device']
            identifier = device['id']
            if not _identifier(identifier) or identifier in devices:
                raise ValueError
            devices[identifier] = device
        hubs, assigned, hub_ids = [], set(), set()
        for wrapper in content['hubs']:
            hub = wrapper['hub']
            identifier = hub['id']
            if not _identifier(identifier) or identifier in hub_ids or not isinstance(wrapper['deviceIds'], list):
                raise ValueError
            hub_ids.add(identifier)
            selected = []
            for device_id in wrapper['deviceIds']:
                device = devices[device_id]
                if str(device.get('deviceType', '')).lower() != 'zappi' or device.get('isDeleted'):
                    continue
                if device_id in assigned:
                    raise ValueError
                assigned.add(device_id)
                serial = device['serialNumber']
                if not isinstance(serial, str) or not re.fullmatch(r'[0-9]{1,32}', serial) or serial in serials:
                    raise ValueError
                if device.get('timeZoneRegion') not in (None, '', 'Europe/London'):
                    raise ValueError
                serials.add(serial)
                selected.append(serial)
            if selected:
                hubs.append(HistoryHub(identifier, tuple(sorted(selected))))
        return tuple(hubs)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise PortalError('Unsupported portal device inventory') from None


def completed_cutoff(now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('An aware time is required')
    return datetime.combine(now.astimezone(UK).date(), time.min, UK).astimezone(UTC)


def first_day(now, last_success=None):
    """UTC coverage of 90 UK dates initially; overlap seven dates after success."""
    today = now.astimezone(UK).date()
    start = today - timedelta(days=90 if last_success is None else 7)
    if last_success is not None:
        start = min(start, last_success.astimezone(UK).date() - timedelta(days=7))
    return datetime.combine(start, time.min, UK).astimezone(UTC)


def parse_hourly(groups, serials, day, start, cutoff):
    """Joules to CSV-equivalent kWh. Missing records/nd never become zeroes.

    The public mapper binds a group by dropping its one-character prefix, uses
    UTC date parts and sums six diversion/boost counters. Explicit records with
    omitted zero counters matched the complete-day portal CSV in isolation.
    """
    if any(t.tzinfo is None or t.utcoffset() is None for t in (day, start, cutoff)):
        raise ValueError('Aware UTC coverage is required')
    day = day.astimezone(UTC)
    if day.time() != time.min:
        raise ValueError('A UTC midnight is required')
    result, missing = {}, 0
    try:
        for serial in serials:
            matches = [rows for key, rows in groups.items()
                       if len(key) == len(serial) + 1 and key[0].isascii() and key[0].isalpha() and key[1:] == serial]
            if len(matches) > 1:
                raise ValueError
            seen, valid = {}, set()
            for row in matches[0] if matches else []:
                parts = [row['yr'], row['mon'], row['dom'], row.get('hr', 0), row.get('min', 0)]
                if any(type(value) is not int for value in parts) or parts[4] != 0:
                    raise ValueError
                stamp = datetime(*parts, tzinfo=UTC)
                if not day <= stamp < day + timedelta(days=1):
                    continue  # Bound endpoint inclusivity; never duplicate adjacent days.
                flag = row.get('nd', False)
                if type(flag) not in (bool, int):
                    raise ValueError
                values = [row.get(key, 0) for key in ENERGY_FIELDS]
                if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in values):
                    raise ValueError
                amount = sum((Decimal(str(value)) for value in values), Decimal(0)) / Decimal(3600000)
                value = float(amount.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))
                item = (bool(flag), value)
                if stamp in seen and seen[stamp] != item:
                    raise ValueError
                seen[stamp] = item
                if flag or stamp < start or stamp + HOUR > cutoff:
                    continue
                result[f'{serial}|{stamp.isoformat()}'] = value
                valid.add(stamp)
            expected = {day + offset * HOUR for offset in range(24)
                        if day + offset * HOUR >= start and day + (offset + 1) * HOUR <= cutoff}
            missing += len(expected - valid)
        return result, missing
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise PortalError('Invalid portal hourly energy records') from None


def merge_downloaded_energy(ledger, remote, local):
    """Preserve historical manual intervals; only portal-owned keys may refresh."""
    energy = dict(ledger.get('energy', {}))
    owned = set(ledger.get('portal_energy_keys', []))
    for key, value in remote.items():
        if key not in energy or key in owned:
            energy[key] = value
            owned.add(key)
    energy.update(local)
    owned.difference_update(local)
    ledger['energy'] = energy
    ledger['portal_energy_keys'] = sorted(owned)


def remember_statistic_baselines(ledger, local):
    """Keep prior counter anchors meaningful when adding earlier observations.

    Recorder retains old baseline rows. They must carry the cumulative value at
    that instant, rather than remain zero in the middle of a partial backfill.
    These are counter anchors, never fabricated energy intervals in the ledger.
    """
    existing = ledger.get('energy', {})
    owned = set(ledger.get('portal_energy_keys', []))
    anchors = {serial: set(stamps) for serial, stamps in ledger.get('statistic_baselines', {}).items()}
    for source in (existing, {key: value for key, value in existing.items() if key not in owned}, local):
        earliest = {}
        for key in source:
            serial, value = key.split('|')
            stamp = datetime.fromisoformat(value)
            earliest[serial] = min(earliest.get(serial, stamp), stamp)
        for serial, stamp in earliest.items():
            anchors.setdefault(serial, set()).add((stamp - HOUR).isoformat())
    ledger['statistic_baselines'] = {serial: sorted(stamps) for serial, stamps in anchors.items()}


def apply_saved_corrections(ledger, local):
    """Explicit overrides survive an old CSV; a new nonzero manual value wins."""
    corrections=ledger.setdefault('manual_energy_corrections',{})
    for key,item in list(corrections.items()):
        original,replacement=item['original_kwh'],item['replacement_kwh']
        if key in local and local[key] not in (original,replacement):
            del corrections[key]
            continue
        ledger['energy'][key]=replacement
        ledger['portal_energy_keys']=[k for k in ledger.get('portal_energy_keys',[]) if k!=key]


def correct_cached_zeros(ledger, remote, hours, now, serial=None):
    """Validate the entire explicit selection before changing any saved interval."""
    if not hours or len(hours)>24 or len(set(hours))!=len(hours):
        raise ValueError('Choose between one and 24 distinct UTC hours')
    plan=[]
    saved=ledger.get('manual_energy_corrections',{})
    for value in hours:
        stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
        if stamp.tzinfo is None or stamp.utcoffset()!=timedelta(0) or stamp.minute or stamp.second or stamp.microsecond:
            raise ValueError('Corrections require explicit UTC interval starts')
        if stamp+HOUR>completed_cutoff(now):raise ValueError('Only completed days can be corrected')
        candidates=[key for key in remote if key.split('|')[1]==stamp.isoformat() and (serial is None or key.split('|')[0]==serial)]
        if len(candidates)!=1:raise ValueError('Each hour must match exactly one cached charger')
        key=candidates[0];replacement=remote[key];old=ledger['energy'].get(key)
        if type(replacement) not in (int,float) or not math.isfinite(replacement) or replacement<=0:
            raise ValueError('Each correction needs positive cached portal energy')
        if key in saved and old==saved[key]['replacement_kwh']:
            continue
        if old!=0:raise ValueError('Only existing zero readings can be corrected')
        plan.append((key,replacement))
    for key,value in plan:
        ledger.setdefault('manual_energy_corrections',{})[key]={'original_kwh':0,'replacement_kwh':value,'source':'portal_cache','applied_at':now.astimezone(UTC).isoformat()}
        ledger['energy'][key]=value
    return len(plan)
