# Automatic Octopus EV estimates — 0.3.0a5

The optional downloader obtains the same EV consumption, unit prices and estimated
costs used by Octopus's signed-in **My home & EV data** export. It uses a fixed,
read-only Kraken GraphQL query through the already configured Octopus Energy
integration. It does not automate a browser or save another password/API key.
The Octopus client owns authentication, token refresh, its session and connection.

## Enable

After a settings/history backup, open this integration's **Configure** dialog.
Select the home's Octopus import previous-day-rates event, confirm hourly Zappi
energy and accept estimated adjusted prices. Enable **Automatically recover
Octopus EV prices for the same home and charger** only when the selected import
meter and the single cached charger belong to that home. It defaults to off.
Multiple cached chargers require an explicit future binding design; automatic
selection is withheld. CSV imports still support explicit charger selection.

A new Octopus sign-in is unnecessary when its integration is already connected.
If that integration loses authentication, repair its existing connection privately;
this integration never asks for its credentials or reads its stored secrets.

## Schedule and recovery

Startup and the existing 15-minute recovery timer process at most one completed
UK day per attempt. Missing recent days take priority. Missing coverage can be
recovered up to 90 days back, bounded by the first cached Zappi day. The last
three days are checked about every six hours, and the rest of the last 14 days
about daily, to receive revised estimates. Older complete imports are retained;
use the explicit day action if a supplier revision outside 14 days needs review.
Startup/retry progress survives HA restart. Source availability may lag several days.

Each request includes the portal's noon padding on adjacent days and separate raw
and modelled measurements, each capped at 100 rows. The padded window contains at
most 98 half-hours across UK clock changes. Unexpected pagination, missing intervals,
GraphQL errors or unsupported statistics reject the whole day. No partial day is
applied and missing data never becomes zero-priced charging. Incomplete days retry
after six hours while other due days can progress. Transport failures back off one
hour. A persisted 61-second minimum between this downloader's requests also applies
after restart. Source requests time out after 45 seconds and unload cancels them.

## Preview or recover an explicit day

```yaml
action: myenergi_history.download_octopus_ev_history
data:
  day: '2026-12-09'
```

Preview writes neither ledger nor statistics. Review the returned source date,
interval count/hash, before/after Zappi cost and latest imported interval. To apply:

```yaml
action: myenergi_history.download_octopus_ev_history
data:
  day: '2026-12-09'
  apply: true
  confirm_same_account: true
```

The confirmation is already covered by enabling the automatic same-home option.
A preview result can be reused for five minutes, avoiding a second provider request
when applying it. Without a date the action selects the next due day. Responses
include `pending`, `deferred`, `retry_later`, `up_to_date`, `preview`, `applied` or
`no_change`. Existing prices remain available during all deferred states.

## Identity, price validation and preservation

The configured event must uniquely match an import meter in the existing Octopus
account runtime. Every response must contain exactly one property matching that
meter point. A hash of the account/meter/charger binding is retained locally;
changing the binding pauses automatic recovery rather than applying another
account's prices. Account and device identifiers are never required in Git.

The portal uses modelled statistics when present, otherwise raw statistics. Only
explicit EV peak/off-peak price groups are accepted. Simultaneous positive groups,
missing groups, wrong units/currency, malformed/nonfinite values or arithmetic
mismatches reject the day. Costs and unit prices are **pence**, despite the currency
label being GBP; values are divided by 100 once, with no extra VAT. This contract
was checked against exported CSV values. Zero-EV rows do not establish a discount.

The existing supplier-price layer is updated with source hashes/provenance. Manual
prices retain precedence. Zappi energy, sessions, saved corrections, existing
standard rates and statistic IDs/timestamps remain intact. Only changed cost
series are published. The separate supplier series uses Octopus's own estimated
EV costs and is not added to grid cost. [CSV pricing and display rules](octopus-ev-csv.md)
still apply, including withholding a supplier cumulative update across gaps.

## Compatibility and evidence

The query was derived from the supplier's public dashboard assets and validated
through Octopus Energy **19.3.0**. It uses that integration's
[`async_run_graphql_query`](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/blob/v19.3.0/custom_components/octopus_energy/api_client/__init__.py)
method, which upstream labels a **debugging interface**. This is an optional,
version-sensitive compatibility seam, not a guaranteed supplier export API.
Missing/changed capabilities fail closed and preserve existing data. This code
never supplies arbitrary user queries and never invokes charging mutations.

Two real completed days matched all 96 CSV EV intervals exactly, including energy,
prices, estimated costs and zero-EV price withholding. Local tests cover source
validation, clock changes, scope changes, cost-only application, preview/replay,
source revisions, scheduled startup/timer operation, cooldown persistence and
cancellation. Real Recorder acceptance in isolated HA 2026.12.1 uses the privately
verified source responses and a synthetic fallback tariff. Authentication itself
was verified separately through the existing real-account client; credentials
were not copied into the isolated test. Private reports retain account-specific
coverage, preservation and deployment evidence.


Version 0.3.0a6 adds a [read-only download status sensor and card](octopus-ev-status.md),
including separate supplier-pending, failure and stale-data states. Unsupported
or invalid source responses now report `failed`; valid incomplete days remain
`pending`. Both retain existing prices.

Version 0.3.0a8 supports valid mixed EV allocations using the verified supplier
CSV selection, with a bounded retry for failures from the earlier parser.
[Response recovery and its export semantics](octopus-ev-response-recovery.md).
