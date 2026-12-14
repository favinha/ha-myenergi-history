# Solar and combined grid history

Powerwall **Solar Export** measures solar production; **Solar Import** is energy
flowing the other way and is normally near zero. Select Solar Export under Energy
settings → Solar production energy, and Solar Power for production power. Existing
recorded production appears without importing or modifying statistics.

Sources: [Powerwall sensor definitions](https://www.home-assistant.io/integrations/powerwall/)
and [Octopus Energy dashboard setup](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/setup/energy_dashboard/).

## Why grid import can appear as zero today

Octopus's previous-consumption external statistics contain delayed historical
data. Combining those imports with current exports and battery readings makes
today's Summary incomplete. An existing Octopus Home Mini can supply today's
whole-meter energy, but its live costs remain provisional and can differ from
later historical costs. A Powerwall site meter may cover a smaller electrical
scope than the whole meter, particularly where an EV branch is outside its CTs.
Validate coverage before substituting it.

## Optional combined statistics

`myenergi_history.configure_grid_summary` creates two independent statistics:

- `myenergi_history:grid_import_energy` (kWh)
- `myenergi_history:grid_import_cost` (GBP)

The default is preview only. Select four original source statistics measuring
the same import meter: historical energy and cost, plus live energy and total
cost. The live inputs must be `sensor.*` entities with recorded cumulative sums.
Energy must use kWh and costs GBP. Never use a unit-price sensor as total cost.
Inputs must be distinct and cannot be this integration's own statistics.

Provide `from_date` as the first UK date whose history should appear. Check that
the preview covers the required dates before changing Energy settings. Initial
start dates are bounded to the previous 366 days. Source bindings and start date
cannot change after publishing; this prevents mixing meters or shifting the
cumulative baseline. These private IDs are stored in Home Assistant only.

To save, pass `apply: true` and `confirm_same_meter: true`. This enables refreshes
every five minutes and after Home Assistant starts. Source data comes exclusively
from local Recorder; this feature makes no supplier requests and needs no new
credentials. It does not alter Energy preferences or any input statistics.

For each **completed UTC hour**, the calculation chooses exactly one energy/cost
pair. A historical pair takes priority. Otherwise, a live pair is provisional.
When both historical values arrive, they replace the provisional pair and all
following cumulative sums are recomputed in the two new series. A missing cost
does not get paired with energy from a different source. Accepted historical
values are retained if an upstream series becomes unavailable. Missing hours are
omitted and reported, rather than fabricated as zeros. Historical changes use
Recorder's existing Energy API semantics, preserving the first-ever supplier
hour and the resumed source's change after a gap. Live counter differences
still require adjacent hours, so a live outage cannot become a single-hour
spike. The current incomplete
hour is excluded; Energy therefore follows Recorder's hourly cadence.

The complete derived ledger is retained privately across restarts. Automatic
refreshes reread the last seven days, keeping all earlier accepted hours. Pass
`full_refresh: true` to recheck older corrections across the configured range.

## Energy dashboard and status

After separate validation and backup, replace the existing grid import energy
and total-cost sources with the two new statistics. **Do not add them alongside
the old import source**, which would double count consumption. Keep the grid
export source separate. Use a whole-meter power entity for the Now view when
available; a Powerwall site-power entity may exclude an EV branch.

Add **Grid summary status** to the dashboard. It reports historical, provisional,
incomplete, stale, failed or disabled, plus missing/provisional hour counts and
latest hourly coverage. Live costs are estimates until the historical cost
source supplies those hours. Stale means the latest included hour ended over two
hours ago. Failure retains the previously published result, which must not be
treated as a fresh total. No account or meter IDs appear in this status sensor.

The [example status card](../examples/grid-summary-status-card.yaml) shows
provisional values and missing hours together, plus the included-hour boundary
and last refresh. This is the current sync status across all dates, independent
of a selected historical chart date. The built-in Energy card customizer only
controls its existing cards; the example can be placed on a regular dashboard
with a link to Energy Summary.

To stop refreshing, call the action with `enabled: false, apply: true`. Existing
derived and original statistics remain. To roll back the display, reselect the
original Energy sources; no historical-statistic deletion is necessary.

## Validation and deployment boundary

Source selection, gaps, counter resets, nonfinite values, delayed cost recovery,
cumulative continuity, unit guards, persistence and unload behavior have tests.
The feature is opt-in and disabled by default. Installing it does not change the
live dashboard. Validate against a redacted copy of actual hourly inputs in an
isolated Home Assistant instance before enabling it on a real installation.

On 13 December 2026, the candidate passed **251 checks** (90 pure calculations,
159 Home Assistant fixture checks, two current-release lifecycle checks).
Isolated **Home Assistant 2026.12.2** also accepted redacted recorded hourly data:
withholding two supplier hours used provisional pairs; completing those inputs
was picked up by the real five-minute timer without manually refreshing the
combined series. Historical daily totals then matched their source exactly,
while current-day values stayed provisional. All original isolated statistics
and all input source rows were unchanged by the bridge. A restart with the
temporary validation helper removed preserved settings, source rows and all
derived rows, and resumed refreshes. The read-only action preview also passed
through Home Assistant's Actions UI after restart.

The separate live solar source correction was backed up and verified against
recorded production without rewriting statistics.

The live deployment preflight found first-ever and sparse supplier boundaries
absent from the original two-day test sample. Version **0.3.0a10** adds regression
coverage using the real HA 2026.12.2 Recorder API and preserves the original
Energy display changes at those boundaries. The suite now has **253 checks**:
91 pure calculations, 159 fixture checks and three current-release Recorder/
lifecycle checks. Historical gaps are still reported; live fallback can fill
only hours with adjacent recorded energy and cost counters.

The owner then authorized live deployment. The build was installed after a fresh
encrypted settings/history backup, with a separate private rollback copy of the
original Energy preferences, charging dashboard and source files. Existing
statistic identities, timestamps and values were preserved. The import energy
and total-cost mappings were replaced by the new pair within the existing grid
connection. Solar, battery, export/compensation and device-history settings were
retained; whole-meter current demand now supplies grid power. The status card
was added to the charging dashboard without replacing its existing cards.
Historical Summary totals, provisional coverage, source gaps and a real live
five-minute refresh were verified. Costs sourced from live readings continue
to be estimates until supplier history arrives. Missing source history remains
explicitly flagged instead of being presented as complete.
