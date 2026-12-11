# Supplier EV price and cost estimates — 0.3.0a4

Octopus's signed-in **My home & EV data** page provides a CSV with separate home
and EV consumption, unit prices and **estimated** costs. This supplies historical
EV prices which a retained dispatch archive may not establish. It includes peak
EV charging as well as discounted charging; a cheap default rate on a zero-EV
row is not evidence of discount eligibility.

## Import a reviewed export

1. Open the [Octopus account dashboard](https://octopus.energy/dashboard/), then
   My Energy and My home & EV data. Select a completed historical date range in
   its download section. The latest available data may lag by several days.
2. Save the export privately in HA's `myenergi_history` CSV folder, naming it
   `octopus-home-ev-<description>.csv`. Do not commit account data to Git.
3. Preview the import:

```yaml
action: myenergi_history.import_octopus_ev_history
data:
  filename: octopus-home-ev-example.csv
```

4. Review the source period/hash, source energy/cost, affected record count, Zappi
   before/after estimated cost and matching coverage. Confirm the export belongs
   to the configured import account and selected charger. The CSV contains no
   account or device identity, so the importer cannot prove this automatically.
5. After a fresh settings/history backup, apply:

```yaml
action: myenergi_history.import_octopus_ev_history
data:
  filename: octopus-home-ev-example.csv
  apply: true
  confirm_same_account: true
```

If multiple chargers have imported energy, provide `charger_serial`. The existing
hourly interpretation confirmation and adjusted-rate opt-in are required. Preview
writes no ledger or statistics. Apply performs no portal/provider requests and
does not import energy or sessions. CSV files are not picked up automatically;
this explicit action is needed for subsequent supplier exports.

## Price precedence and display

Only a positive supplier EV consumption interval supplies an EV-specific price.
CSV prices and cost columns are pence including tax if applicable; each is divided
by 100 exactly once. The importer never adds VAT again or extends an observed
price to absent intervals. Peak EV prices may increase an earlier estimate; the
goal is to reflect the source, not always reduce costs. Explicit manual prices
retain precedence. Other chargers retain their existing prices.

The existing `myenergi_history:zappi_<serial>_estimated_cost` is recomputed using
these matched EV prices and existing rates elsewhere. Zappi energy remains the
existing hourly measurement, split evenly between its half hours. Prices are not
assigned from zero-EV rows, even when the CSV displays a cheap default price.
Consequently a supplier/Zappi timing difference may leave some charging priced
at the fallback tariff. The response reports matched and unmatched half hours.

The separate `myenergi_history:zappi_<serial>_octopus_ev_estimated_cost` statistic
aggregates the supplier's **own estimated EV cost** to hourly cumulative GBP. It
uses the supplier's reported consumption basis. It is not substituted for Zappi
energy, added to the grid cost or represented as a verified EV bill. Whole-meter,
EV and Zappi energy may differ because they are different measurements/allocations.
Compare aligned periods and retain the estimate labels.

Both cost statistics work with standard HA statistic cards (`stat_type: change`)
and the Energy date selector. A supplier card must state that only imported CSV
dates are covered; a newer Zappi day may still use the existing tariff estimate.

## Validation, revision and preservation

The complete file validates before any write: exact columns, finite numbers,
nonnegative consumption, source cost/price arithmetic, explicit timezones,
complete aligned half hours, completed UK days, contiguous coverage and complete
UTC hours. Invalid or conflicting duplicate intervals reject the whole file.
Identical duplicate rows are deduplicated. Up to 20,000 rows and 5 MiB are accepted.
The arithmetic tolerance is 0.0005 pence per row, allowing the supplier's displayed
five-decimal rounding; larger mismatches fail. DST repeats remain distinct UTC
intervals. A missing interval never becomes zero-price charging.

Applied rows retain the source SHA-256; import metadata records provenance and
coverage. Reimporting the same file has no effect. An explicitly applied revised
export replaces only its supplied intervals; omitted intervals are not deleted.
Disjoint imports can update their supported Zappi prices, but the supplier
cumulative series is withheld until their combined coverage is contiguous.
Existing statistics are not cleared when coverage is incomplete, so check the
response and source dates before relying on a previously published value.

Energy, sessions, correction records and manual rates are unchanged. Statistics
are written through HA's external-statistics API with existing IDs and timestamps;
only supported cost revisions change their cumulative sums. Normal sync/restart
retains the CSV price layer. Disabling adjusted-rate estimates stops its use for
Zappi pricing; the separate supplier-reported series remains a historical source.

## Evidence — 11 December 2026

The implementation passes **160 local checks**: 81 pure/parser/transport checks,
77 HA fixture checks and two HA 2026.12.1 storage/lifecycle checks. Coverage includes
unit conversion, zero-EV defaults, peak prices, charger scope, manual precedence,
malformed/conflicting/future data, DST, preview, replay and cost-only publication.

The real-account CSV was validated privately and exercised in isolated HA
2026.12.1 through the public actions and real Recorder. The acceptance uses a
known synthetic fallback price, not a claim about the account's actual base
tariff. Supplier costs match the export directly; Zappi prices match an independent
half-hour calculation. All original energy rows and ledger fields remain intact.
Process-restart and normal-sync replay passed in isolation. A subsequent live
update was completed after an encrypted settings/history backup and a separate
private ledger/statistics snapshot. Every installed source file matched the tested
commit; configuration validation and startup passed. The live checks confirmed
identical original energy rows, preserved statistic IDs/timestamps, unchanged
energy/session/correction/manual-rate data and unchanged Energy preferences. An
independent half-hour calculation matched both published costs. Reimporting both
files wrote nothing, and an integration reload preserved the statistics digest.
The charging dashboard now distinguishes Zappi estimates from the supplier EV
estimate and states the imported coverage dates. Private account-specific coverage,
totals and deployment evidence stay in the local report.

No new credentials, dispatch-control calls or automatic authenticated supplier
export endpoint are introduced. Exports are obtained through the signed-in UI.


Version 0.3.0a5 adds an optional [automatic source](automatic-octopus-ev-history.md)
through the existing Octopus integration. Manual CSV import remains available;
CSV files themselves are not automatically discovered or uploaded.
