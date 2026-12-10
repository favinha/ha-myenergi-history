# Historical tariff recovery and explicit energy corrections — 0.3.0a2

This development build continues on `v0.3/octopus-rate-recovery`. It adds bounded
Octopus tariff recovery and auditable corrections for explicitly selected manual
zero readings. Existing statistic identities, CSV files, charging controls and
Octopus controls are retained.

## Recover missing tariffs

Select the existing Octopus import **previous-day rates event** in the integration
options. Enable **Recover missing Octopus tariff rates automatically**, or call
`myenergi_history.recover_rates` manually. Its response reports recovered and
missing slot counts and how many cost series were published, without account IDs.

The adapter reuses the already configured Octopus Energy client. It reads no API
key and creates no additional credential store. It matches the event's meter
binding to exactly one import meter in the cached account, then uses that meter
point's dated tariff agreements. Today's tariff is never extended backwards over
an absent agreement. Conflicting agreements or an ambiguous account binding stop
recovery. The adapter calls only the client's read-only electricity-rates method.
The normalized account shape and client contract were verified against installed
Octopus Energy **19.3.0**; future internal API changes may require an adapter update.

Each invocation processes at most four seven-day tariff windows, pausing one
second before each call, with a 45-second timeout per window. The upstream client
handles pagination and day/night tariff selection. Its REST prices are in pence;
this adapter converts them to GBP exactly once. Event rate attributes are already
GBP and are not converted again. Capped, malformed or conflicting prices are not
used. Negative rates are permitted. Existing event, adjusted and manual prices
retain precedence; successful earlier windows survive a later failure.

Automatic recovery is off by default. When enabled, startup and the daily 08:00
UK sync check for gaps. Pending recovery resumes every 15 minutes; failures or
uncovered agreements defer further attempts for an hour. The retry deadline is
saved with the ledger. Tariff-event callbacks reprice locally without making
rate requests themselves. Enabling rate recovery alone does not enable portal
history downloading.

Cost statistics retain the existing `_estimated_cost` identity. They are published
only when every nonzero historic energy hour has both half-hour rates. An
incomplete tariff series remains explicitly incomplete; missing prices do not
become zero. Recovered standard prices do not reconstruct historical Intelligent
dispatch eligibility. Previously captured adjusted rates remain opt-in, with the
same precedence and limitations.

## Correct only explicitly approved zeros

`myenergi_history.correct_cached_zeros` accepts one to 24 distinct `hours`, each
an explicit UTC interval-start timestamp. An optional `charger_serial` is needed
if a timestamp could match multiple chargers. The action requires the existing
hourly interpretation confirmation and positive energy in the validated portal
cache. It rejects nonzero manual values, current-day intervals, ambiguous charger
matches, malformed timestamps and invalid cached amounts.

The whole selection validates before any correction is committed. The ledger
stores original zero, replacement value, portal-cache provenance and application
time. The old CSV is not rewritten. Explicit corrections are reapplied after old
CSV imports, so stale zeros cannot silently undo them. A newly supplied different
nonzero manual value supersedes and removes the saved override. Repeating the
same correction has no additional effect. No unrelated manual value is changed.

Use a fresh settings/history backup and retain a comparison snapshot before
applying corrections. Cumulative energy and estimated-cost sums are recomputed
through the existing statistics API; statistic IDs and timestamps are not renamed
or deleted. Backfilling/correcting consumption legitimately changes cumulative
sums after those intervals. A code-only rollback does not undo imported data.

## Display charging estimates

Keep whole-meter Octopus costs attached to the grid connection. Show the Zappi
`_estimated_cost` statistic in its own clearly labelled statistic card, alongside
the existing Zappi energy statistic. Do not add EV cost again to household grid
costs. Home Assistant's standard statistic card accepts external statistics and
can follow an Energy date selector using `period: energy_date_selection` and
`stat_type: change`. A yesterday card with a calendar day offset of -1 is useful
because imported energy excludes the current UK day.

These are grid-equivalent estimates, assuming uniform consumption within an hour.
They do not allocate Powerwall/solar energy, standing charges or charging losses,
and are not a verified EV bill. The cost display must retain this distinction.

## Verification before deployment

The initial regression calls failed because the recovery/correction actions were
absent, while the existing sync withheld costs with incomplete tariffs. The fixed
suite passes **141 local checks**: 68 parser/transport checks, 71 HA fixture tests
on HA 2026.10.4, and two lifecycle checks on HA 2026.12.1.

The isolated HA 2026.12.1 acceptance used its real normalized energy and independent
Recorder database with a deterministic synthetic tariff provider, without copying
Octopus credentials from live. The actual public actions corrected exactly three
selected zero intervals, retained all other energy and sessions, recovered the
complete required test-rate coverage in 13 bounded windows and published equal
energy/cost row counts. Cost sums matched the known fixture price. A process
restart and replay preserved every statistic and made no repeated tariff calls.
A separate action-level check verifies that one invalid requested hour prevents
all corrections and statistics writes. The temporary acceptance helper and its
synthetic prices are removed before leaving the isolated instance running.

This evidence proves the HA integration path and persistence with known prices;
it does not claim that synthetic fixture prices are the real account tariff.
The following section records real live tariff recovery and display evidence.

## Live deployment verification — 10 December 2026

The owner authorized deployment after the isolated acceptance. A fresh encrypted
Home Assistant settings/history backup completed first. A separate private ledger,
statistics and source rollback snapshot was retained on that installation. No
credentials or account identifiers were copied into this repository.

Build `50612123d125280c2f4d1a8fef8ba5c13a71b936` passed all three CI jobs before
deployment. All 14 deployed source files matched their tested hashes. The source
update left the ledger digest and every existing statistics row unchanged; HA's
configuration check passed and HA 2026.12.1 restarted successfully on 0.3.0a2.

Real recovery through the existing Octopus Energy 19.3.0 client completed in
bounded batches, reaching zero missing charging-rate slots and publishing the
estimated-cost series. Previously captured standard and adjusted prices and
manual-rate precedence were retained. Automatic rate recovery is enabled.

The explicitly selected zero corrections were the only hourly energy changes.
All original statistic identities and timestamps and session records were
retained. Recorder energy and cost series matched recomputation from the saved
ledger. Repeating the correction recovered no additional rates, corrected zero
additional hours, and retained the same data and cumulative sums.

The grid connection now uses the Octopus external historical consumption and
matching historical cost statistics. Its checked day no longer showed the former
over-reported-consumption warning. Solar, battery, export and live-power mappings
were retained. A separate UI-managed charging-history dashboard displays yesterday
and selectable-date energy and estimated costs, plus daily charts. Checked values
matched the ledger; EV estimates were not added to household grid costs.

This real-account evidence validates recovery and display, not bill accuracy or
historical Intelligent dispatch eligibility. Missing whole-meter consumption days
in the upstream Octopus statistics are a separate limitation; tariff recovery does
not manufacture meter readings. Existing unrelated manual rounding differences
were left unchanged. No charging controls were used. Full account-specific totals
and backup references remain in the owner's private local deployment report.

## Primary references

- [Octopus Energy 19.3.0 API client](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/blob/v19.3.0/custom_components/octopus_energy/api_client/__init__.py)
- [Octopus historical Energy dashboard mapping](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/energy_dashboard/#previous-day-consumption)
- [HA statistic cards and dynamic date selection](https://www.home-assistant.io/dashboards/statistic/#dynamic-date-selection)
