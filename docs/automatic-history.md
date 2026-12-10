# Automatic portal history downloads — development 0.3.0a1

Work continues on `v0.3/octopus-rate-recovery`. This is an opt-in development
feature tested first in the isolated Home Assistant instance and subsequently
installed on live HA after explicit authorization and a fresh encrypted backup.
Main and the existing statistic identities are preserved. The dated deployment
results below distinguish the isolated tests from the live checks.

## Enable and operate

1. Open **Settings → Devices & services → myenergi Historical Energy → Configure**.
2. Confirm the hourly-average/interval-start interpretation, keep or privately
   connect the portal session, and enable **Automatically download myenergi history**.
3. Keep the existing tariff selection and adjusted-rate preference as appropriate.
   These remain local reads from the existing Octopus integration.

Downloads cover the owned UK Zappi chargers returned by the signed-in account's
hub/device inventory. No charger controls, schedules, device API keys, business
classifications or sharing settings are changed. Invitation-based shared accounts
are not included, and other device types are discarded. An unsupported Zappi timezone stops discovery
instead of guessing its calendar.

- Enabling downloads or starting HA catches up through the last completed UK day.
- The initial plan covers 90 UK dates. UTC requests also cover the boundary hours
  and UK clock changes; a plan can therefore require 91 UTC dates.
- Each batch processes at most seven UTC hub-days and at most 32 planned portal
  operations. Requests are serialized, with a one-second delay before each
  planned operation. The existing transport permits one bounded 401 renewal/replay.
- Pending batches resume every 15 minutes and after restart. The first backfill
  can take several hours at that cadence. Completed plans refresh at **08:00
  Europe/London**, accounting for GMT/BST.
- Later plans overlap seven UK dates before the previous successful cutoff,
  extending farther back after an outage. They do not truncate older history.
- Tariff-change events reprice already available history without downloading it
  again. Manual **Synchronise historical Zappi energy** also downloads a batch
  when automation is enabled; it remains CSV/cache-only otherwise.

The **Download myenergi history** action explicitly downloads one batch and imports
its validated cache even when the automatic schedule is off. It requires the
energy confirmation and a saved portal connection. Its optional response reports
progress, remaining days, cached counts and gaps without account/device IDs.
**Start a full backfill** restarts the 90-day plan without deleting previously
saved history. A completed plan does not guarantee gap-free source coverage:
`coverage_complete` and gap counts distinguish the two.

Network/format failures defer further attempts for one hour. HTTP 429 defers them
for six hours; manual actions also respect this backoff. Authentication rejection
starts private reauthentication. There is no fast retry loop.

## Data interpretation and preservation

The client adds the read-only `GET /api/Product/UserHubsAndDevices` operation to
its two known history operations. It matches `content.hubs[].deviceIds` to
`content.devices[].device.id`, retaining only the hub ID and owned Zappi serials.
Names, registration codes, profile fields and unrelated device details are not
kept in the downloaded-history cache.

Hourly data comes from `POST /api/Graphs/DevicesOfHubDataHourly`, with one UTC
midnight and `duration: 24`. The device group's one-character prefix is stripped
only when the remaining serial matches the discovered charger; no group prefix
is guessed. The observed account uses `U`.

For each explicit, non-missing UTC hourly record, energy is the sum of
`h1d+h2d+h3d+h1b+h2b+h3b`, divided by 3,600,000, rounded to three decimals like the
portal's CSV export. Omitted counters on an otherwise present record represent
zero, as verified against a complete real export. An absent record or a truthy
`nd` flag is a gap, never a fabricated zero. Conflicting duplicate hours, invalid
values and malformed timestamps stop the current batch without advancing that
day's checkpoint. The current local day and out-of-request boundary rows are not
imported. UTC handling preserves the distinct hours of both DST transitions.

Charging sessions come from `GET /api/ChargeLogs/DownloadData`. A successful JSON
empty string is an observed no-sessions result. Non-empty exports require the
known CSV schema. Requests overlap adjacent dates; session identity remains
charger plus plugged timestamp. Incomplete sessions are excluded and ambiguous
UK clock-change session rows are counted and skipped rather than assigned a
guessed UTC instant. Session delivery is used for reconciliation, never added to
hourly energy. Session date-filter inclusivity and vendor retention remain
undocumented; request padding, overlap and gap reporting do not prove completeness.

A private atomic cache, `.storage/myenergi_history.downloads`, keeps normalized
energy, normalized sessions, account binding, cursors, retry deadlines and gap
observations. It excludes raw responses, passwords, tokens, authorisation names
and friendly names. It is mode 0600 on supported POSIX systems, not encrypted.
The renewable credential store stays separate. Each day is checkpointed only
after its hourly and session responses validate, and each checkpoint is read
back from actual disk before continuing. A cancelled disk write finishes before
the downloader can unload. Previously completed days survive later failures.

The download cache is durable before its contents enter the existing energy
ledger. If the process stops between those operations, a subsequent sync imports
the saved cache. Existing manual intervals remain authoritative. Retained counter anchors are rewritten to the cumulative value at their existing
UTC instant when earlier history is added, avoiding false zero resets in the
middle of the series. They do not add fabricated energy intervals. Only intervals
previously marked as portal-owned can be revised by a later portal response;
local CSV files take precedence and remove that portal ownership marker. The
existing energy/statistics IDs, manual tariff precedence and optional adjusted
rates are unchanged. Missing new data never deletes a previous observation.
Disconnecting removes credentials and disables automatic downloads, while
retaining imported statistics and downloaded history.

Backfilling genuinely new earlier intervals changes recomputed cumulative sums,
while preserving the existing interval values and avoiding duplicate additions.
It is not a promise that every historic cumulative reading stays numerically
identical after additional earlier consumption is discovered. Live statistics
must remain backed up and be compared before any later deployment of this build.

## Device Use CSV compatibility

The current public exporter writes Device Use CSV timestamps in UTC. New entries
therefore default to **Portal export (UTC)**. Existing entries and legacy YAML
retain their previous **Legacy UK local timestamps** interpretation unless the
owner explicitly changes it. Automatic hourly API parsing always uses UTC,
independently of that legacy file setting. Charging-session CSVs retain their
separate UK local-time interpretation.

Changing the CSV setting does not migrate or remove already imported intervals.
Existing BST-era manual files/ledger data need an alignment review before changing
that option; no automatic repair, statistic deletion or timestamp shift is made.

## Verification and limits

- Current public application/mapper assets were fetched again and matched the
  previously inspected sources byte-for-byte. Device wrappers and group mapping
  were then verified through the isolated HA session.
- One complete real day, all 24 hours including zero-energy hours, matched the
  manually exported Device Use CSV to three decimal places. Raw multi-phase field
  summing is tested synthetically; the physical sample was single-phase.
- All 125 local checks passed: 65 pure parser/transport checks, 58 HA fixture
  tests on HA 2026.10.4, and two storage/lifecycle checks on HA 2026.12.1.
  They cover UTC/GMT/BST boundaries, schema validation, missing hours,
  duplicates, source precedence, durable checkpoints, restart recovery, partial
  failure, backoff, account binding, connection renewal, option defaults, unload,
  cold-start callbacks and the 08:00/15-minute schedule.
- Real-account acceptance checks use the isolated HA Recorder, with an independent
  manual CSV fixture. Results are recorded below.

This remains an undocumented portal API. Retention, account-specific sharing,
three-phase physical hardware and long-term service changes are not guaranteed.
The integration does not reproduce the UI's interpolation or smoothing. Gaps are
reported rather than filled, and estimated costs remain dependent on available
rates rather than actual billing or solar/battery attribution.

## Real-account acceptance results

The isolated Home Assistant 2026.12.1 instance completed all 90 UK dates across
91 UTC request dates, with no missing-hour or ambiguous-session observations.
The owned inventory and real grouped hourly schema were accepted without copying
browser tokens. All pre-existing manual hourly values survived the backfill.

Automatic startup began the plan. A restart resumed the exact saved checkpoint.
Remaining batches were advanced through the public download action, retaining
normal request pacing. A subsequent seven-day overlap completed without changing
the energy ledger. Recorder had one row per hourly observation plus its retained
baseline; cumulative energy remained monotonic. Repeating the final download and
import preserved Recorder row count and every stored value. Recorder verification
used an explicit queue synchronization barrier and a fresh read-only database
connection, avoiding transient counts while imports were in flight.

The empty-string session response encountered during real testing exposed a
parser issue; the parser now treats that successful response as no sessions.
Already checkpointed days survived that failure. No vendor rate-limit response
was bypassed. An earlier isolated test established real renewal and restart
persistence; this acceptance run did not force a new real token renewal.
Synthetic tests exercise expiry/renewal through the actual HA portal runtime.

The final normalized cache was mode 0600. The temporary acceptance helper was
removed, leaving the normal integration and automatic schedule in the isolated
instance. Real exports, account/device IDs, credentials and database contents
remain outside Git. The isolated acceptance phase left live unchanged; the owner
subsequently authorized the separate deployment below.

## Live deployment and verification — 10 December 2026

A fresh encrypted Home Assistant backup completed before any source replacement,
including settings, history and installed apps. The recovery kit had already been
saved privately by the owner. A second local, restricted comparison snapshot
retained the previous integration source, ledger, import options and this
integration's statistic rows; it contains no copied renewable credentials.

The deployment fetched only the exact tested commit
`d077b084fa52cb016c75bda1318e695a8ec2b15c` and explicit integration source paths.
All 13 files passed the expected SHA-256 checks, Python compilation and JSON
validation before replacement. Source replacement left the ledger and statistic
rows unchanged. Home Assistant's configuration check passed before restart.
After restart, the same statistic rows and values were retained. A local rate
update had added the two new preservation-metadata sections to the ledger;
existing hourly values, sessions and manual rates were unchanged.

The existing entry loaded version 0.3.0a1. Automatic downloads were enabled
through its options flow, retaining the selected Octopus rates event, adjusted
rate preference, hourly confirmation, legacy CSV timezone and saved connection.
The saved connection worked without another private sign-in. No credentials or
browser tokens were copied into deployment commands.

The automatic first batch succeeded. Remaining batches were advanced through
`myenergi_history.download_history`, retaining all normal request bounds and
pacing. The full 90-UK-date plan completed with no reported missing-hour or
ambiguous-session observations. All original hourly values, sessions, manual
rates and statistic timestamps/identities survived. Fresh read-only Recorder
checks confirmed monotonic cumulative energy and agreement with the complete
ledger. Adding earlier history legitimately recomputed the cumulative totals;
it did not change the original interval energy values.

A subsequent seven-day overlap also completed. After the imports settled, a
fresh read-only comparison found the same Recorder row count and every stored
value as before that replay. All 13 installed source files still matched the
exact tested commit, the normalized cache was mode 0600, and no retry deadline or
pending backfill remained. The entry stayed configured, with automatic downloads
enabled. Normal scheduling now refreshes at 08:00 Europe/London.

No statistic was deleted, renamed or manually adjusted. Recorder and CSV files
were not replaced. No charging controls, Octopus controls or device API keys were
changed, no additional runtime test component was installed on live, and no
release or new PR was created. This was not a restore rehearsal, a new forced live
renewal test, or proof of billing accuracy. Marketplace still records the prior
installation reference; a default-branch reinstall could replace this manually
installed development build.

### Public source snapshot

The current public application and mapper assets were re-fetched on 10 December
2026 and matched the inspected source byte-for-byte:

- [Application asset](https://myaccount.myenergi.com/assets/index-DBovFX_d.js),
  SHA-256 `c2f038c16d00ada4cba5d46acc361112e62083a87714838f5efce449bd7e6a79`.
- [Mapper asset](https://myaccount.myenergi.com/assets/index-B6a_QxcH.js),
  SHA-256 `bf54e5a0f7662af89842132adfa6d44044e14a473b8ff7ee3e0131d9dacd30e2`.

These bundled assets can change; their interpretation was corroborated against
the isolated account and a complete exported UTC day, not assumed from names.
