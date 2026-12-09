# Portal history investigation — 9 December 2026

## Status and scope

Read-only investigation of the signed-in personal myenergi account. PR #1 was
already merged when this investigation began. At the owner's request, this work
continues on `v0.3/octopus-rate-recovery`, without another PR or changes to main.
No Home Assistant installation, statistics, ledger, charging controls or device
API keys were changed. The previously exposed token was not opened, copied or
used as a development credential. No passwords, browser storage, cookies, raw
HARs, account IDs, hub IDs or real serials are included in this repository.

## Authentication findings

Evidence: the signed-in portal UI and its public JavaScript bundle
[`index-DBovFX_d.js`](https://myaccount.myenergi.com/assets/index-DBovFX_d.js),
as served on the investigation date. Asset names and implementation can change.
These are implementation observations, not a vendor-supported API contract.

| Finding | Evidence level |
| --- | --- |
| AWS Cognito through Amplify, region eu-west-2 | Confirmed in active public application configuration |
| API `Authorization: Bearer …` uses the Cognito **ID token** | The portal's request helper obtains `fetchAuthSession().tokens.idToken` |
| Username/password login uses Amplify sign-in, default `USER_SRP_AUTH` | Public application call path; no password was entered or collected |
| OAuth code flow is configured for hosted/social sign-in | Public configuration, with the portal origin as redirect destination |
| Expired ID/access tokens trigger refresh, then stored tokens are updated | Public Amplify token-orchestrator call path |
| Refresh calls Cognito `GetTokensFromRefreshToken` | Active token-refresher implementation; supports returned refresh-token replacement |
| Successful live renewal, lifetime, rotation and reauthentication behavior | **Unverified**; no fresh login or forced renewal was performed |

The distinction between ID and access tokens matters: a future provider must
return the current **ID** token to this portal client. Presence of OAuth config
does not establish that arbitrary Home Assistant callback URLs are accepted.
Do not repurpose the portal's public client configuration for an unverified
callback, collect browser tokens, or introduce a manual token-paste field.

## Historical endpoint findings

| Operation | Observed contract |
| --- | --- |
| `GET /api/ChargeLogs/DownloadData` | Parameters: `zappiSerials`, `dateFormat`, `fromDate`, `toDate`, `timezone`; response is a JSON string containing CSV |
| `POST /api/Graphs/DevicesOfHubDataHourly` | JSON body: `hubId`, `dayTimestampsUtc` (epoch milliseconds), `duration`; response envelope has `status` and `content`, grouped by device |

The client deliberately exposes only these operations. It requests one charger
per session export and one 24-hour UTC period per hourly request. Range
inclusivity, maximum range, pagination, retention, sharing/invitation behavior
and rate limits remain unverified. The UI's larger range limits are not adopted
as a tested API guarantee. Discovery of hub/charger IDs is still pending.

The application source also offers personal/business/friendly-name filters;
this client does not request those optional filters or change classifications.
Read-only charging history was visible in the current signed-in browser.

## Energy and timestamp validation

The public mapper
[`index-B6a_QxcH.js`](https://myaccount.myenergi.com/assets/index-B6a_QxcH.js)
sums `h1d+h2d+h3d+h1b+h2b+h3b` for Zappi. Its hourly divisor is 3,600,000;
the high-resolution mapper has a different divisor and must not be reused.
Record dates are assembled in UTC; omitted `hr` defaults to zero. A truthy `nd`
marks missing data. The graph also fills/interpolates and smooths points, so a
CSV match alone does not prove every graph value is directly measured.

Validation performed privately, with no raw account data committed:

- A completed-day Device Use export downloaded successfully with 24 hourly rows.
- Two hours visible in the earlier non-authentication response screenshot were
  compared to the matching day's locally exported CSV. Summed energy divided by
  3,600,000 matched both CSV values when rounded to its three decimal places.
- This supports the joule-to-kWh interpretation for those samples. It is not a
  full-day, three-phase, missing-data or DST validation. It does not prove solar
  versus battery attribution or billing-grade accuracy.
- The first browser download-wait attempt timed out; a subsequent verified
  Apply action produced the completed-day file. No HAR was exported.

Hourly responses remain raw device groups in the client. There is no automatic
conversion, interpolation, zero fill or statistics write. UK local days can
contain 23 or 25 hours; `duration: 24` is used only for explicitly UTC-midnight
requests, not treated as a local-day guarantee.

## Implementation and tests

`portal.py` provides a caller-owned aiohttp session plus a renewable ID-token
provider interface. It decodes the JSON string export, validates hourly
envelopes, bounds response size and request time, disables redirects, and
redacts connection/authentication errors. A 401 asks the provider to renew once
and replays the read-only request once. A second 401, 403 or 429 stops the sync;
there is no automatic retry loop. The provider itself is **not implemented**.
Use a session without credential tracing/default authentication, preferably
with a `DummyCookieJar`.

`parse_sessions_csv()` reuses the existing session parser in memory. File imports
continue to stream the CSV through the same parser. Session keys, duplicate
handling, cutoff rules, rate recovery, storage keys and statistic IDs are
unchanged. The client is not imported by HA setup or exposed in configuration.

Run:

```sh
python -m pip install 'aiohttp>=3.11,<4'
python -m unittest discover -s tests -v
python -m compileall -q custom_components
```

31 tests passed locally on Python 3.14.6 with aiohttp 3.14.5. The new tests use a
local HTTP server and synthetic identities only. They cover the two wire
contracts, wrapped CSV and existing ledger parsing, one-time 401 renewal/replay,
repeated 401, 403, 429, redirects, malformed/non-JSON/oversized responses, invalid
device groups, empty groups, input validation, redacted provider/connection
errors, cancellation, DST ambiguity and completed-session cutoffs. They do not
authenticate to Cognito or call a live myenergi endpoint. CI uses Python 3.13.

## Blocked and remaining work

1. Establish a private, repeatable initial authorization mechanism and observe a
   successful renewal using only redacted operation names/statuses. A signed-in
   browser session establishes UI access, not independent HA authorization. The
   current browser automation interface exposes DOM/UI and downloads, not a
   redacted network-response stream; no browser-token extraction was attempted.
2. Implement the renewable provider, secure credential lifecycle and private
   reauthentication flow after the above is verified. No user action or token
   paste is needed for the code in this commit; automated sign-in is blocked.
3. Validate whole-day hourly data, three-phase fields, missing records and both
   DST transitions against CSV, before any automatic energy ingestion.
4. Verify endpoint boundaries, limits and device discovery, then connect the
   existing 90-day/rolling-seven-day planner, overlap/deduplication and failed-run
   recovery to the remote client. End-to-end scheduled portal sync is pending.
5. Test on a separate HA instance before touching the working installation.
   Native upload, dedicated sync diagnostics and the unified dashboard remain
   separate unfinished features. No release or deployment is implied.
