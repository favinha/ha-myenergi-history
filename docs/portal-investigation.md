# Portal history investigation — updated 10 December 2026

**Current follow-up:** the development branch now has opt-in automatic downloads,
owned-device discovery, restartable backfill and validated hourly ingestion.
See [automatic history and isolated acceptance results](automatic-history.md).
The earlier missing-feature statements below describe dated snapshots. After isolated acceptance, the owner authorized a backed-up live deployment;
the linked report now includes live backfill and replay-preservation checks.

The initial findings below were gathered on 9 December. Live sign-in and renewal
were subsequently verified as recorded in the 10 December update.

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
| Fresh private sign-in | `InitiateAuth` and `RespondToAuthChallenge` both returned HTTP 200 on 9 December |
| Successful live renewal | `GetTokensFromRefreshToken` returned HTTP 200 on 10 December, after a normal reload |
| Exact lifetime, rotation configuration, revoked-session reauthentication | Still unverified against this account |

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
there is no automatic retry loop. The renewable provider was subsequently added
as described in the dated update below.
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

1. Implement a private initial authorization flow within the integration. The
   browser's private sign-in and live renewal are now verified; they do not grant
   this Python client independent credentials. No browser-token extraction or
   manual token-paste field is used. Device discovery is still pending.
2. Connect the tested renewal provider to the private sign-in flow and secure,
   atomic application storage, plus a private reauthentication path. These HA
   connections remain disabled; no credentials from the live session were
   transferred to Python or Home Assistant.
3. Validate whole-day hourly data, three-phase fields, missing records and both
   DST transitions against CSV, before any automatic energy ingestion.
4. Verify endpoint boundaries, limits and device discovery, then connect the
   existing 90-day/rolling-seven-day planner, overlap/deduplication and failed-run
   recovery to the remote client. End-to-end scheduled portal sync is pending.
5. Test on a separate HA instance before touching the working installation.
   Native upload, dedicated sync diagnostics and the unified dashboard remain
   separate unfinished features. No release or deployment is implied.


## Live renewal and provider update — 10 December 2026

### Browser checks

After the owner privately signed in on 9 December, the browser showed successful
Cognito `InitiateAuth` and `RespondToAuthChallenge` POST operations (HTTP 200).
On 10 December, with the same portal session open, the investigator cleared the
Network request list and reloaded the page normally. The portal made a Cognito
`GetTokensFromRefreshToken` POST to the eu-west-2 endpoint and received HTTP 200.
The dashboard stayed signed in without an additional prompt. This was normal
portal renewal; no console code, token editing, forced expiry or clock change
was used.

The Charging Sessions page was then opened through the portal. Its read-only
`GET /api/ChargeLogs/ChargingSessions` returned HTTP 200 and populated the table.
This confirms history access after renewal in this browser session. It does not
constitute a live Python-client or Home Assistant test, nor another verification
of the CSV download endpoint.

Only request metadata, status and the operation name in the non-secret
`X-Amz-Target` header were examined. Cognito payload/response tabs, portal Bearer
headers, browser token storage and credential values were not opened or copied.
No HAR was exported. Native browser control was unavailable during the earlier
attempt; it resumed after the owner restored the visible window. The former
claim that network metadata could not be inspected is superseded by these UI
observations.

### Renewal provider

`CognitoTokenProvider` now implements the verified operation. It accepts a private
`CognitoTokens` object from a future application sign-in flow and a configurable
public client ID. No account-specific configuration is hard-coded. The provider
caches ID tokens, renews within 30 seconds of expiry, coalesces overlapping forced
renewals, and preserves the refresh token when no replacement is returned.

An optional asynchronous callback must atomically save renewed credentials (or
clear them on `None`) before the ID token is exposed to the caller. If saving or
cancellation interrupts a successful rotation, the new credentials remain
pending in memory; the next call retries saving instead of resubmitting the old
refresh token. This is not durable recovery across a process crash: the final
storage/lifecycle design still needs validation. Without a callback, the provider
is explicitly memory-only.

Revocation, refresh-token reuse, missing users and unauthorized sessions clear
credentials and require private sign-in. Throttling and transient failures do
not automatically retry. Redirects, malformed/oversized responses and unsafe
header values are rejected, and errors/repr omit credentials. No refresh-token
rotation setting, token lifetime, revocation or expiry configuration was changed
on the real account. Rotation compatibility is tested locally, not inferred as
enabled on this account.

The operation and its optional rotated refresh-token response were also checked
against the [AWS API reference](https://docs.aws.amazon.com/cognito-user-identity-pools/latest/APIReference/API_GetTokensFromRefreshToken.html).
Use a dedicated session without default credentials, cookie handling or request
tracing. The provider does not implement initial SRP sign-in, OAuth callbacks,
MFA, HA credential storage or a user-facing authentication form.

### Validation

49 tests pass locally on Python 3.14.6 with aiohttp 3.14.5, including the original
31 tests. Added tests cover the renewal wire contract, cached expiry margin,
forced refresh, concurrent callers, rotated and non-rotated refresh tokens,
optional device keys, failed/cancelled saves, clearing rejected credentials,
rate limits/transient errors, redirects, invalid/oversized responses, redacted
errors and credential repr, unsafe header values, and a complete synthetic
history-401 → Cognito-renewal → history-success sequence.

The private browser session was used only by the portal itself. No real tokens
were supplied to these tests or the Python provider. Existing HA setup, storage
keys, statistics and charging controls remain unchanged. The production
integration still imports local files only; automated portal sync is pending.


## Private initial sign-in follow-up — 10 December 2026

The HA configuration, private credential storage and runtime lifecycle are now
implemented in development. These supersede the earlier missing-initial-flow
status above. See [the separate authentication report](private-authentication.md)
for the exact behavior, isolated tests and limitations. No new real-account
login or live HA deployment was performed; remote historical ingestion and
scheduled sync remain unfinished.
