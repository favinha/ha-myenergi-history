"""Recover retained, post-interval Intelligent rate observations without API calls.

Completed dispatches and next-day forecasts cannot establish a discounted price.
These are observed HA estimates, never a claim about the supplier's final bill.
"""
from datetime import datetime, timedelta, timezone
import math

UTC = timezone.utc
HALF = timedelta(minutes=30)
KINDS = ('previous_day_rates', 'current_day_rates', 'previous_consumption_rates')
PREFIX = 'octopus_energy_electricity_'


def stamp(value):
    result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError('A timezone is required')
    return result.astimezone(UTC)


def effective_rates(ledger, allow_adjusted):
    rates = dict(ledger.get('rates', {}))
    if allow_adjusted:
        rates.update(ledger.get('adjusted_rates', {}))
        rates.update({key: item['gbp_per_kwh'] for key, item in ledger.get('intelligent_rate_evidence', {}).items()})
    rates.update(ledger.get('manual_rates', {}))
    return rates


def observed_discounts(snapshots, binding, energy, cutoff, now):
    """Accept explicit GBP prices observed after a completed half-hour ended.

    Each snapshot is (source kind, event timestamp, state-write timestamp, attrs).
    Requiring both timestamps prevents a restored forecast becoming past evidence.
    Conflicting post-interval prices for a slot are withheld rather than guessed.
    """
    first = min((stamp(key.split('|')[1]) for key in energy), default=cutoff)
    candidates, forecast, invalid = {}, set(), 0
    for kind, occurred, written, attrs in snapshots:
        if kind not in KINDS or attrs.get('event_type') != PREFIX + kind:
            continue
        if (attrs.get('mpan'), attrs.get('serial_number')) != binding or attrs.get('is_export', False) is not False:
            continue
        try:
            at = min(stamp(occurred), stamp(written))
            if at > now:
                continue
        except (ValueError, TypeError, OverflowError):
            invalid += 1
            continue
        rows = attrs.get('rates', [])
        if not isinstance(rows, (list, tuple)):
            invalid += 1
            continue
        for row in rows:
            try:
                if row.get('is_intelligent_adjusted') is not True or row.get('is_capped'):
                    continue
                start, end = stamp(row['start']), stamp(row['end'])
                if start < first or end > cutoff:
                    continue
                if start.minute not in (0, 30) or start.second or start.microsecond or end - start != HALF:
                    raise ValueError
                value = row['value_inc_vat']
                if isinstance(value, bool):
                    raise ValueError
                price = float(value)  # HA event prices already use GBP.
                if not math.isfinite(price):
                    raise ValueError
                key = start.isoformat()
                if at < end:
                    forecast.add(key)
                    continue
                versions = candidates.setdefault(key, {})
                item = {'gbp_per_kwh': price, 'observed_at': at.isoformat(), 'source_kind': kind}
                if price not in versions or versions[price]['observed_at'] < item['observed_at']:
                    versions[price] = item
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                invalid += 1
    accepted = {key: next(iter(values.values())) for key, values in candidates.items() if len(values) == 1}
    return accepted, {'conflicting_slots': sum(len(v) > 1 for v in candidates.values()),
                      'forecast_only_slots': len(forecast - candidates.keys()), 'invalid_observations': invalid}


def recovery_plan(ledger, observations):
    """Keep existing overrides and manual precedence; never increase a saved price."""
    pending, conflicts = {}, 0
    rates = effective_rates(ledger, True)
    saved = ledger.get('intelligent_rate_evidence', {})
    for key, item in observations.items():
        if key in saved:
            conflicts += saved[key]['gbp_per_kwh'] != item['gbp_per_kwh']
            continue
        if key in ledger.get('manual_rates', {}):
            continue
        current = rates.get(key)
        if current is not None and item['gbp_per_kwh'] >= current:
            continue
        pending[key] = item
    return pending, conflicts


async def retained_observations(hass, selected, energy, cutoff, now):
    """Discover the same import meter's registered rate entities, including renames."""
    from functools import partial
    from homeassistant.helpers import entity_registry as er
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.history import get_significant_states

    state = hass.states.get(selected) if selected else None
    registry = er.async_get(hass)
    entry = registry.async_get(selected) if selected else None
    if state is None or entry is None or entry.platform != 'octopus_energy':
        raise ValueError('Select a registered Octopus import rates event')
    binding = state.attributes.get('mpan'), state.attributes.get('serial_number')
    if not all(binding) or state.attributes.get('is_export', False) is not False:
        raise ValueError('Select an available Octopus import rates event')
    prefix = PREFIX + f'{binding[1]}_{binding[0]}_'
    if entry.unique_id != prefix + 'previous_day_rates':
        raise ValueError('Select the Octopus import previous-day rates event')
    sources = {}
    for kind in KINDS:
        entity = registry.async_get_entity_id('event', 'octopus_energy', prefix + kind)
        candidate = registry.async_get(entity) if entity else None
        if candidate and candidate.config_entry_id == entry.config_entry_id and candidate.device_id == entry.device_id:
            sources[entity] = kind
    history = await get_instance(hass).async_add_executor_job(partial(
        get_significant_states, hass, now - timedelta(days=90), now,
        entity_ids=list(sources), include_start_time_state=False,
        significant_changes_only=False, no_attributes=False))
    snapshots = [(kind, old.state, old.last_updated, old.attributes)
                 for entity, kind in sources.items() for old in history.get(entity, [])]
    # The current snapshot may not have reached Recorder's queue yet.
    snapshots.extend((kind, current.state, current.last_updated, current.attributes)
                     for entity, kind in sources.items() if (current := hass.states.get(entity)) is not None)
    recovered, report = observed_discounts(snapshots, binding, energy, cutoff, now)
    return recovered, {**report, 'source_entities': len(sources), 'snapshots_checked': len(snapshots)}
