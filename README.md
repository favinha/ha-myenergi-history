# myenergi Historical Energy — v0.3.0a10 development

**Development preview: opt-in automatic portal downloads, private sign-in and CSV imports.**
Read-only historical energy and estimated costs for owned UK Zappi chargers.
Charging controls and device API keys are unchanged.

## Current follow-up: solar and grid Summary

Version **0.3.0a10** adds an optional, separate grid import history that uses live
energy/cost pairs provisionally until the historical supplier pairs arrive.
It preserves the original source statistics and refreshes from local Recorder
every five minutes. A diagnostic status sensor flags provisional, missing,
stale or failed coverage. Preview is the default; publishing requires matching
meter confirmation and does not change Energy settings. See the
[solar source correction and grid history guide](docs/grid-summary.md).
The grid feature passed 253 automated checks and isolated HA 2026.12.2 scheduled
refresh/restart validation. It was deployed to the owner's live instance after
an encrypted backup, with original statistics preserved. New installations
keep it disabled until explicitly configured.
The boundary follow-up preserves first-ever and sparse historical Energy API
changes, while live counters still require adjacent hours. Earlier dated sections describe prior
releases.

## Earlier follow-up: supplier EV price history

Version **0.3.0a4** imports reviewed Octopus **My home & EV data** CSV estimates.
It uses EV-specific prices only where supplier EV consumption is positive, retains
peak charging prices, preserves Zappi energy/manual prices, and publishes the
supplier's own estimated EV cost separately. Preview is read-only; importing
requires explicit account/charger confirmation. See [the CSV guide and validation](docs/octopus-ev-csv.md).
The suite has 160 checks, with real-export acceptance in isolated HA 2026.12.1.
Supplier and Zappi amounts remain estimates on different consumption bases;
neither is added again to household grid costs. Further supplier exports use the
explicit import action; automatic myenergi downloads continue independently.

## Earlier follow-up: retained Intelligent discounts

Version **0.3.0a3** adds preview and explicit recovery of retained post-interval
Intelligent price observations. It excludes forecasts and completed-dispatch
guesses, preserves energy history, and passed 151 local checks plus isolated HA
restart/replay acceptance. See [the evidence requirements and results](docs/intelligent-discounts.md).
The initial read-only live audit found no additional eligible retained prices;
the supported discounts were already applied. The later supplier CSV investigation
above provides a separate historical source.

## Current follow-up: charging costs and reviewed corrections

Version **0.3.0a2** adds recovery of missing historic Octopus tariff rates through
the existing connection and explicit, durable corrections for selected manual
zeros. See [the recovery, correction and cost-display guide](docs/charging-costs.md).
The changes passed 141 local checks and isolated HA restart/replay acceptance.
The tested build is deployed on live HA 2026.12.1 after an encrypted backup.
Real Octopus recovery completed with no missing charging-rate slots; the selected
zero corrections, statistic preservation and separate charging-cost dashboard
were verified. See the guide for the dated deployment evidence and limitations.

## Current setup: automatic history (10 December 2026)

On `v0.3/octopus-rate-recovery`, version **0.3.0a1** adds an initial 90-day
backfill, seven-day overlap, durable restart checkpoints and an 08:00 UK daily
schedule. Automatic downloads are off by default. Enable them in the integration's
configuration after confirming the hourly interpretation and connecting privately.
CSV imports remain available, with existing manual values taking precedence.

Read [the automatic-download guide and test results](docs/automatic-history.md)
before installing. The complete real-account backfill, restart recovery and
idempotent overlap were tested on isolated Home Assistant 2026.12.1. The owner
then authorized deployment to live HA after a fresh encrypted settings/history
backup. Live backfill and overlap replay passed with the original hourly values,
statistic identities and options preserved. See the guide for the dated evidence.
Back up settings and Recorder before upgrading; retain the existing statistic IDs.

The suite has 125 checks: 65 parser/transport tests, 58 Home Assistant fixture
tests and two latest-version storage/lifecycle checks. Costs remain estimates
and require complete historical rates; gaps are reported rather than filled.
This is a development alpha, not a production release. HACS/hassfest validation,
physical three-phase validation and long-term portal compatibility are pending.

## Earlier versions and investigation notes

The dated sections below retain the implementation history. Their missing-feature
and test-status statements describe those older snapshots; the current guide
above supersedes them.

## Installation (manual)

1. Back up Home Assistant. Copy `custom_components/myenergi_history` into `/config/custom_components/`.
2. Create `/config/myenergi_history/` and put the Device Use CSV exports there, retaining their `myenergi-graph-energy-usage-*.csv` names.
3. Confirm with myenergi that the hourly kW values are hourly averages and timestamps mark the beginning of an hour. Only then enable the following in `configuration.yaml`:

```yaml
myenergi_history:
  confirm_hourly_average: true
  hour: 8
  minute: 0
```

4. Confirm HA timezone is Europe/London, restart, and call `myenergi_history.sync` in Developer Tools > Actions. Scheduled imports run at 08:00 HA local time. They read local files only; downloading is manual for this version.
5. Under Energy > Individual devices select `myenergi_history:zappi_<serial>_energy` after Recorder processes the queued statistics. Verify the first day and subsequent days against the portal before relying on the result.

The importer excludes the current local day and future data, merges overlapping exports by serial and timestamp (newest file modification wins), retains a persistent ledger, and recomputes cumulative statistics to avoid duplicate additions. Retain your source CSVs. Do not remove existing statistics while changing the interpretation of the source data. Missing hours are not filled; gaps may reflect incomplete exports. Ambiguous or nonexistent local DST timestamps are rejected rather than guessed. The current parser supports the exact sample heading `My home-<serial> (kW)` only.

## Optional estimated cost

Supply `/config/myenergi_history/rates.csv` with one applicable tariff rate per half hour, e.g. (illustrative rates only):

```csv
start,gbp_per_kwh
2026-12-07T23:00:00+00:00,0.07
2026-12-07T23:30:00+00:00,0.07
```

Use historical effective rates, including verified eligible Intelligent Octopus dispatch discounts. The importer assumes energy is evenly distributed across each hour when rates differ. It estimates grid-equivalent costs, not actual billed EV costs; solar, Powerwall, losses and standing charges are not attributed. If rates are missing for any nonzero hour, the cost series is not updated. Previously imported cost statistics may remain visible and stale. Rate and energy corrections are retained and cumulative statistics recomputed. The estimated cost is an external GBP statistic; it is not a dedicated live HA sensor. Do not add it to household grid costs (double counting).

## Outstanding work

- Verify portal authentication, report download endpoints, permissions and rate limits. No credentials or session cookies are needed by this prototype. Do not share credentials or tokens in chat.
- Verify hourly averages, timestamp conventions, export completeness, and daylight saving handling with myenergi.
- Implement automated portal download, 90-day initial backfill and rolling seven-day fetch, authenticated Octopus history/dispatch adapter, manual upload UI, session parsing and reconciliation, diagnostics and dedicated summary sensors.
- Test Recorder and Energy Dashboard integration in actual HA 2026.11+; HACS repository publishing and config flow are not included. HACS-style layout is provided only.

## Tests

`python -m unittest discover -s tests -v` (standard library only). These exercise the pure parser and cost calculations, not the HA runtime.

## v0.2.0 development update (2026-12-08)

This alpha extends the original prototype. The section above describes the original version; the instructions below supersede its YAML setup instructions. Existing statistic IDs and storage key are preserved. Back up `/config/.storage` and Recorder before upgrading. Do not edit the storage ledger by hand.

### Configuration

1. Copy the integration directory as above. Restart HA.
2. Settings > Devices & services > Add integration > myenergi Historical Energy. Confirm the hourly-average/interval-start assumption only after verifying it. Legacy YAML configuration is imported into a single config entry; remove the old YAML block after successful migration. Scheduling is fixed at 08:00 Europe/London, including DST, regardless of HA's local timezone; legacy custom hour/minute settings are not retained.
3. Place the Device Use and Charging Sessions exports in `/config/myenergi_history/`, keeping the original filename prefixes. The `myenergi_history.sync` action imports them manually. The scheduled sync reads all available exports; it retains old historical records and replaces matching keys from newer files. Existing data is not truncated to 90 days. Never include real exports in Git.
4. Optional: select the **previous day rates** event from the existing Octopus Energy integration (import meter only). At each sync the current event's rate attributes are copied into the ledger. Historical manual `rates.csv` takes precedence. Rates adjusted for Intelligent dispatches are retained separately and excluded unless you opt in. Capped rates are skipped. Check the meter, tariff, configured Intelligent mode and actual bill. No Octopus controls or services are called. The event only provides rates available when read: missing dates must be supplied manually; no automatic REST/account backfill yet. If cost coverage is incomplete, the existing cost statistic may remain stale; do not use it for billing.
5. Use Developer Tools > Actions > `myenergi_history.sync` to reimport. Select the existing `myenergi_history:zappi_<serial>_energy` statistics under Energy > Individual devices. HA Recorder runtime remains untested. If you have already configured another Zappi consumption statistic, do not add both.

### Reconciliation and data semantics

- Usage: same hourly-average assumption and local-time cutoff as v0.1.0. The 7-day rolling window and 90-day initial backfill dates are implemented as a pure planner, not a remote download. Manual imports may include any prior date.
- Sessions: complete sessions keyed by charger serial and plug-in timestamp; overlapping exports replace matching keys. Sessions unplugged on the current day may be stored once complete, but comparison is deferred until the charge stop is before the usage cutoff. Session values are never added to hourly usage. Session identity may be ambiguous if the portal revises the plug-in timestamp; no deletion inference from missing rows. Session records retain reported green energy but not personal authorisation/friendly names.
- Reconciliation: hourly usage is apportioned by overlap with reported first start/last stop; boundary hours assume uniform power, and gaps/paused charging can bias the estimate. Missing usage is flagged rather than treated as zero. Results are stored locally; dedicated session/cost sensors and UI diagnostics are pending. Do not interpret differences as measured charging losses.
- Cost: grid-equivalent estimate only, no verified solar or battery attribution. Hourly data cannot resolve within-hour changes. No actual bill or discounted-rate guarantee. An incomplete rate series does not overwrite the previous cost statistic; verify freshness manually.

### Portal authentication discovery (blocker)

myenergi documents the portal export procedure, but not an authenticated API for these exact CSV exports. No guessed endpoints, hard-coded credentials, or unverified login code is included. Do not generate a new device API key for this purpose (it may invalidate the key used by other integrations).

To implement the transport safely, use a signed-in browser's Developer Tools > Network, then export Device Use and Charging Sessions separately for a short known date range. Determine whether the CSV is returned by an HTTP request or generated locally from JSON. Record only request method, origin and path, non-secret parameter **names** and types, pagination/date/charger selectors, response content type and redacted schema; for authentication record only the redirect origins and whether a documented OAuth/session mechanism exists. Remove cookie, authorization, token, password, account IDs, serials, query values and response data before sharing. Never share a raw HAR, browser profile, or copy-as-cURL containing credentials. If browser automation is required rather than an API, evaluate an isolated local exporter; avoid browser dependencies inside the HA integration. Validate against both real CSV formats, use the least-privilege access available, and only use verified read-only export operations. Manual CSV import remains functional in the interim.

### Release readiness

This is a development alpha in the personal repository. Brand icon, HA runtime test, hassfest and HACS validation are outstanding. Do not publish raw CSV files, credentials or real serial numbers. Validate the integration before creating a release.

### Tests

Run `python -m unittest discover -s tests -v`. Tests cover parsing, duplicate handling, cost calculation, DST rejection, multi-charger session identity, session correction, missing data, rate validation/opt-in and backfill windows. No Home Assistant runtime, portal login or live Octopus API test is claimed.

## v0.3 development: Octopus rate recovery

Manual and scheduled syncs now attempt to recover up to 90 days of saved attributes for the selected previous-day rates event from Home Assistant Recorder. This is a local best-effort recovery, not an Octopus API backfill: only retained and recorded attributes can be recovered (default Recorder retention is 10 days). Older recovered rates fill missing slots only, while the current event can update existing observations. Manual rates retain precedence. The selected event also triggers a sync when its rates change, without waiting for 08:00. Invalid snapshots are skipped; no capped rates are imported and Intelligent-adjusted rates remain opt-in estimates. The sync logs counts of stored hourly rows, sessions, effective tariff slots and uncovered charging slots, without meter identifiers. Existing statistics IDs and ledger keys are unchanged. Portal automation and native uploads remain outstanding. Validate on a test Home Assistant installation before merging.


## Portal client development (9 December 2026)

The development branch now contains an experimental read-only client for the
observed ChargeLogs and hourly-history endpoints, plus in-memory parsing of the
JSON-wrapped session CSV. It is not connected to HA setup or the daily sync.
Cognito sign-in and live ID-token renewal are now verified in the browser, with
successful read-only history access afterward. A tested renewal provider is
included, but the integration still needs its own private initial sign-in and
credential-storage flow. No token-paste field or password collection is included. Existing manual imports,
statistics IDs and ledger keys are preserved.

See [the dated investigation and validation report](docs/portal-investigation.md)
for evidence, tests, sample energy checks and blockers. To run the expanded test
suite, first install `aiohttp>=3.11,<4` in a virtual environment. The integration
uses aiohttp already supplied by Home Assistant; it adds no manifest requirement.


### Renewal update (10 December 2026)

The browser completed `GetTokensFromRefreshToken` with HTTP 200 after a normal
reload, without another sign-in. The charging-history request then returned
HTTP 200. The provider handles cached expiry, concurrent renewals, optional
refresh-token rotation, private save retries and rejected sessions. All 49 tests
pass locally; see the dated report for limits. The Python provider has not been
fed live browser credentials and is not connected to HA setup or scheduled sync.


## Private Home Assistant sign-in development (10 December 2026)

Optional portal sign-in is now available in the configuration flow, including
SMS/authenticator codes, same-account reauthentication, connection options and
credential removal. The password is used once and is not saved. Renewable
credentials are held in a separate local file with restricted permissions;
the file is not encrypted. Initial sign-in verifies the ID token's signature,
issuer, audience and expiry. Existing import settings and statistics are retained.

CSV-only configuration remains the default. Connecting prepares the client but
does not yet enable automatic remote downloads. Private real-account sign-in,
two renewals and saved-session recovery across process restarts have now passed
on an isolated HA instance. That tested source snapshot was subsequently installed
on the working HA instance after an encrypted settings/history backup. Its
existing statistics, ledger and import options were verified unchanged after restart.
The owner then signed in privately on live HA. A check using that saved session
received HTTP 200 and JSON-wrapped CSV from the read-only charging-history export.
The private session file had mode 0600, and existing statistics and ledger were
still unchanged. Live forced renewal was not exercised; renewal remains verified
by the separate isolated tests.
Refresh-token rotation and long-term expiry were not established by this test.
Earlier notes saying the HA sign-in/provider connection is missing are historical;
[the current authentication report](docs/private-authentication.md) records the
implementation, 90 local checks, compatibility versions and remaining limits.


## Automatic Octopus EV history — 0.3.0a5

Optional, read-only downloads now use the existing Octopus Energy connection to
refresh completed EV price/cost history without manual exports. Enable the
same-home option after checking the import-meter binding and backing up.
[Schedule, preview, preservation and compatibility limits](docs/automatic-octopus-ev-history.md).


## EV download status and notifications — 0.3.0a7

A local diagnostic sensor and [dashboard card](examples/octopus-ev-status-card.yaml)
show the latest complete Octopus EV day, last successful check and clear failure
or stale-data warnings. A persistent Home Assistant notification appears for
failed or stale downloads and clears when both warnings have cleared.
[Thresholds, notification behaviour, preservation and tests](docs/octopus-ev-status.md).

## Mixed EV allocation recovery — 0.3.0a8

Completed days containing both discounted and standard EV allocations now follow
the verified Octopus CSV selection without rejecting the whole day. Both groups
remain validated, and old parser failures receive one bounded retry.
[Cause, export semantics, preservation and tests](docs/octopus-ev-response-recovery.md).
