# Mixed EV allocation recovery — 0.3.0a8

A completed half-hour can contain both an EV Low Rate allocation and an EV
Standard Rate allocation with positive consumption. The earlier normalizer
rejected that combination, causing an entire otherwise valid completed day to
fail and repeatedly block the same recovery job.

The failure was reproduced through the no-write download action and a redacted
local replay. Both allocations passed the existing currency, unit, duration and
arithmetic checks. Replacing only the mixed interval made the replay pass.
Current supplier CSV export behaviour was then verified through the signed-in
Octopus dashboard and compared with its read-only query response.

## Selection and validation

When both EV allocations contain energy, the Home & EV CSV selects the off-peak
allocation if its estimated cost is nonzero; otherwise it selects the peak
allocation with nonzero cost. The importer now follows that verified convention.
It validates both allocations before selecting either one, including the group
whose values are not exported. It does not create a weighted tariff or add the
two allocations together.

This preserves the existing meaning of the imported CSV estimate. The exported
EV consumption/cost can represent the selected allocation rather than the sum
of all underlying EV allocations. It remains a supplier-export estimate, not a
verified bill or a complete allocation reconciliation. A single positive
zero-price allocation remains valid. Two positive allocations that both have
zero cost remain ambiguous and are rejected. Duplicate labels, invalid
arithmetic, nonfinite values, wrong currencies/units, conflicting intervals,
unexpected pagination and missing half-hours retain their previous safeguards.

## Retry and preservation

An existing validation failure from the old parser gets one retry with the
corrected parser, after at least 61 seconds from its last attempt. The normalizer
revision is saved with download bookkeeping. Subsequent failures keep the normal
one-hour backoff, and connection failures do not receive this exemption.
Runtime request spacing and persisted cooldowns remain in force, including after
restart. Preview never saves bookkeeping or imported records.

The correction does not change the meter/account/charger binding, authentication,
download schedule, statistics IDs, energy ledger, manual prices or corrections.
Only validated new/revised source estimates can change costs through the existing
apply path. A successful check clears the failure; stale coverage continues to
warn until its own threshold is satisfied.

## Validation

All **236 checks** pass: 81 parser/transport checks, 153 Home Assistant fixture
checks and two current-version storage/lifecycle checks. Regression cases cover
raw and modelled mixed allocations, off-peak/peak precedence, free/negative
prices, validation of the unselected allocation, old-parser retry migration,
transport backoff and recovery without repricing existing CSV-backed data.

All 48 intervals in the failing day match the freshly prepared supplier CSV
exactly for consumption, unit price and estimated cost. They also match the
original saved CSV. Private responses stay outside the repository; committed
tests use synthetic amounts and identifiers.

The real isolated Home Assistant 2026.12.2 instance uses the redacted response
through a synthetic account binding, without copying credentials. Preview writes
nothing, applying recovery publishes zero cost statistics, repeating is
idempotent, and recovered state/request spacing survive process restart. All
2,234 original energy rows are retained. Statistics remain identical after the
test CSV baseline, and the original isolated database, settings and ledger are
restored after testing. A separate local diagnostic view verifies notification
clearance with recent coverage; no synthetic dates or prices from that view are
saved.

The existing Octopus Energy 19.4.0 client successfully executed the same fixed
read-only query during diagnosis. Its response shape was compatible; the mixed
allocation assumption caused the failure. The optional upstream query interface
still carries the [compatibility limits](automatic-octopus-ev-history.md).
