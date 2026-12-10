# Retained Intelligent discount observations — 0.3.0a3

This development build adds `myenergi_history.recover_intelligent_rates`. It can
recover explicitly adjusted prices retained by Home Assistant after a charging
interval ended. It does not reconstruct an arbitrary historical dispatch archive,
and it does not identify final billed prices.

## Preview and apply

Select the existing Octopus import previous-day rates event and retain the hourly
energy confirmation and adjusted-rate opt-in. First preview:

```yaml
action: myenergi_history.recover_intelligent_rates
data: {}
```

The response reports eligible observations, recoverable slots, conflicts, forecast
observations excluded and the estimated cost reduction. Preview does not write
the ledger or statistics. To save eligible lower prices:

```yaml
action: myenergi_history.recover_intelligent_rates
data:
  apply: true
```

Apply changes only cost statistics, with their existing identities and timestamps.
It never imports CSVs, downloads myenergi data, writes energy statistics or calls
charging controls. Saved evidence includes price, observation time and source kind;
it survives restart and old CSV/standard-price replay. Existing standard prices
remain available, and manual prices retain precedence. Disabling adjusted rates
also disables this evidence layer. Repeating apply has no additional effect.

The action reads up to 90 days of locally retained Recorder attributes from the
same registered Octopus meter's previous-day, current-day and previous-consumption
rate events. Registry identities support renamed entities. It verifies import
meter binding on every snapshot; no API key, account credential or dispatch-control
method is needed. The import registry identity is checked even when the optional
`is_export` attribute is absent, as in the 19.3.0 event payload; an explicit export
flag is rejected. Disabled entities and Recorder retention can limit coverage.

## Evidence required

- A rate must explicitly carry `is_intelligent_adjusted: true`, with a finite GBP
  value and a complete, aligned half-hour interval on a completed UK day.
- Both the source event timestamp and the Recorder write timestamp must be after
  the interval ended. Restoring an older forecast cannot make it past evidence.
- Next-day forecasts, capped prices, ambiguous meter bindings and conflicting
  post-interval prices are excluded. Existing overrides are never replaced by a
  conflicting recovered price, and recovery never increases a saved price.
- Completed dispatches alone cannot prove a discount: manual boost charging may be
  mixed with smart charging without a reliable source distinction. Planned
  dispatches may be cancelled. No price is guessed from either list.

These remain observed integration estimates, subject to the upstream integration's
Intelligent mode and dispatch interpretation. They do not replace supplier billing
records, prove historical cap eligibility or allocate solar/battery energy.

## Dated evidence — 10 December 2026

The local suite passes **151 checks**: 75 parser/transport checks, 74 HA fixture
checks and two latest-HA lifecycle/storage checks. The isolated HA 2026.12.1
acceptance exercised the public action through real Recorder history with
synthetic meter identities and a known-price fixture. It verified read-only
preview, forecast exclusion, exact price/cost changes, unchanged energy rows and
ledger fields, restart persistence and idempotent replay. The temporary provider
and fixture prices are removed and the original isolated data restored afterward.

A separate read-only live audit found no additional eligible discounts in retained
observations. The supported discounted slots were already applied; additional
apparent discounts were forecasts without retained post-interval confirmation.
The dispatch cache did not establish older eligible prices. The live build and
statistics remain unchanged while a supplier-issued historical source is checked.
No complete historical Intelligent recovery is claimed by this result.

## Sources

- [Upstream explanation of planned, started and completed dispatches](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/faq/)
- [Local point-in-time dispatch history and its retention limit](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/services/#octopus_energyget_point_in_time_intelligent_dispatch_history)
- [Octopus Energy 19.3.0 current-day rate event contract](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/blob/v19.3.0/custom_components/octopus_energy/electricity/rates_current_day.py)
