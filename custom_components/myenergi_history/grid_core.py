"""Choose one complete energy/cost pair per UTC hour, preserving source history."""
import copy
import math
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
HOUR = timedelta(hours=1)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def increments(rows, *, nonnegative, recorded_changes=False):
    """Keep historical Energy API changes; live counters need adjacent hours."""
    points = {}
    changes = {}
    for row in rows:
        stamp, value = row.get('start'), row.get('sum')
        if not _number(stamp) or stamp % 3600 or not _number(value):
            continue
        if stamp in points and points[stamp] != value:
            raise ValueError('Conflicting hourly source statistics')
        points[stamp] = value
        if recorded_changes and 'change' in row:
            changes[stamp] = row['change']
    result = {}
    for stamp, value in sorted(points.items()):
        if stamp in changes:
            change = changes[stamp]
        else:
            previous = points.get(stamp - 3600)
            if previous is None:
                continue
            change = value - previous
        if not _number(change):
            continue
        change = round(change, 12)
        if nonnegative and change < 0:
            continue
        result[datetime.fromtimestamp(stamp, UTC).isoformat()] = change
    return result


def merge_hours(previous, sources, start, end):
    """Historical pairs replace provisional pairs; accepted history never regresses.

    ``end`` is the start of the current uncompleted UTC hour. Missing input is
    retained or omitted, never fabricated as zero. Every output hour contains
    exactly one pair, so overlapping upstream statistics cannot double count.
    """
    result = copy.deepcopy(previous)
    values = {name: increments(sources.get(name, []), nonnegative=name.endswith('energy'),
                               recorded_changes=name.startswith('historical'))
              for name in ('historical_energy', 'historical_cost', 'live_energy', 'live_cost')}
    stamp = start
    while stamp < end:
        key = stamp.astimezone(UTC).isoformat()
        for source in ('historical', 'live'):
            if source == 'live' and result.get(key, {}).get('source') == 'historical':
                break
            if key in values[source+'_energy'] and key in values[source+'_cost']:
                result[key] = {'energy': values[source+'_energy'][key],
                               'cost': values[source+'_cost'][key], 'source': source}
                break
        stamp += HOUR
    return dict(sorted(result.items()))


def statistics(hours, start):
    """Recompute following cumulative sums after delayed supplier corrections."""
    energy = [{'start': start-HOUR, 'state': 0, 'sum': 0}]
    cost = [{'start': start-HOUR, 'state': 0, 'sum': 0}]
    totals = {'energy': 0, 'cost': 0}
    for key, row in sorted(hours.items()):
        stamp = datetime.fromisoformat(key)
        if stamp.tzinfo is None or stamp < start or stamp.minute or stamp.second or stamp.microsecond:
            raise ValueError('Invalid stored grid hour')
        if row.get('source') not in ('historical', 'live') or not _number(row.get('energy')) or row['energy'] < 0 or not _number(row.get('cost')):
            raise ValueError('Invalid stored grid values')
        for kind, target in (('energy', energy), ('cost', cost)):
            totals[kind] = round(totals[kind] + row[kind], 12)
            if not math.isfinite(totals[kind]):
                raise ValueError('Grid cumulative total is not finite')
            target.append({'start': stamp, 'state': totals[kind], 'sum': totals[kind]})
    return energy, cost
