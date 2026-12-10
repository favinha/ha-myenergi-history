# Private Home Assistant sign-in and storage — 10 December 2026

**Current follow-up:** the development branch now has opt-in automatic downloads,
owned-device discovery, restartable backfill and validated hourly ingestion.
See [automatic history and isolated acceptance results](automatic-history.md).
The earlier missing-feature statements below describe dated snapshots. After isolated acceptance, the owner authorized a backed-up live deployment;
the linked report now includes live backfill and replay-preservation checks.

This is development on `v0.3/octopus-rate-recovery`. The owner privately signed
in through the new form on an isolated Home Assistant 2026.12.1 instance. Two real renewals across separate process starts passed,
including persistence of the first renewed session. The tested source snapshot
was subsequently installed on the live instance after a settings/history backup;
post-restart checks confirmed existing statistics, ledger and options were retained.
Main, external statistic IDs, charging controls and device API keys are unchanged.

## User flow

- New configuration defaults to CSV imports without portal authentication. The
  optional **Connect myenergi portal** checkbox opens a separate sign-in form.
- Existing entries offer **Keep current connection**, **Connect or sign in
  again**, or **Disconnect and remove saved session** under configuration.
- The password field is masked and has no submitted-value default on errors.
  Passwords are used only in the sign-in worker, never in config-entry data,
  options, token files, logs or diagnostics. Python cannot guarantee erasure of
  immutable strings from process memory.
- SMS and authenticator/TOTP challenges get a separate code form. Only the
  short-lived challenge session and canonical username remain in flow memory;
  neither password nor one-time code is retained across steps. Local challenges
  expire after three minutes, or earlier if Cognito rejects them.
- Reauthentication updates the same entry and checks the authenticated account
  against its privately stored subject. A different account is rejected. An
  explicit disconnect clears the binding and permits a subsequent new connection.
- Disconnect and entry removal remove the saved portal session, not imported
  statistics or CSVs. Unload/reload drops runtime credentials and detaches the
  dedicated HTTP session from Home Assistant's managed connector. It keeps the
  persisted session for the next setup. It does not sign out other devices or
  revoke the account's other sessions.

Connecting prepares the authenticated client. Automatic history downloads,
device discovery, backfill and ingestion are still not wired into the sync action.
The existing sync continues to read local CSVs and optional Octopus rates only.

## Authentication implementation

`auth.py` uses the SRP cryptographic helpers from pinned `pycognito==2024.5.1`,
with boto3 calls in Home Assistant's executor. It orchestrates `InitiateAuth` and
`PASSWORD_VERIFIER` itself so Cognito's returned Session is forwarded unchanged.
The library's password reference is cleared before returning a subsequent MFA
challenge. A dedicated unsigned Cognito client has bounded timeouts, one attempt,
a fixed HTTPS endpoint and explicit non-IAM placeholders; it does not discover
or transmit local AWS/IAM credentials.

The service-wide user-pool/client IDs come from the previously observed public
myenergi application bundle. They are not user account IDs or secrets. No real
account, charger, hub or meter identifiers are committed. Successful ID tokens
are checked with Cognito's HTTPS signing-key endpoint: RSA signature, issuer,
audience, expiry, subject and ID-token purpose must match before storage. The
expiry retained locally is bounded by both token claims and `ExpiresIn`.

Unconfirmed new-device metadata is not activated, registered or remembered.
Google/Apple/Facebook OAuth, device-SRP authentication, MFA enrollment, custom
challenges, password changes and account recovery are not implemented. Unsupported
security steps fail closed and refer the user to the official portal. No security
setting is disabled to make sign-in work.

## Credential storage

`credentials.py` keeps the account subject, ID token, refresh token, expiry and
optional previously confirmed device key in `.storage/myenergi_history.auth.<id>`.
The ID in the filename/config-entry reference is random and contains no account
information. Config entries/options contain this opaque reference and ordinary
import settings, not password or token values. Username is not separately saved;
ID tokens can themselves contain personal claims.

The file uses `Store(private=True, atomic_writes=True)`, with mode 0600 on supported
POSIX systems. This restricts file access; it **does not encrypt credentials**.
The file and any backups containing it must be protected as Home Assistant
credentials. No additional encryption-key or password storage is introduced.

Released Home Assistant versions can log and swallow write failures. Every save
therefore reads the actual on-disk envelope back and compares it to the expected
payload, without logging the data. One integration-owned lock serializes saves,
loads and removal. A cancelled write is allowed to finish before cleanup/removal
can acquire the lock, preventing a late executor write from recreating a removed
file. A retired connection rejects subsequent stale save callbacks.

The renewal provider saves a rotated session before returning the new ID token.
Failed/cancelled saves keep the rotation pending in memory for a save retry. On
revocation the token fields are cleared, retaining only the private account
binding needed for same-account reauthentication. An optional portal-storage
problem does not prevent existing CSV/statistics imports. Missing token data
starts private reauthentication; unreadable storage produces a redacted warning
and can be managed through connection options.

Credential-file writes and Home Assistant entry-reference updates are separate
operations, not a database transaction. Normal failures clean up the newly
created file. A hard process crash in that narrow handoff can leave an unused
private file; automatic orphan-file scavenging and crash recovery are not
implemented. Reconnecting after lost/unreadable account-binding data can require
an explicit disconnect first. These limits must be considered before release.

## Tests and compatibility

All external authentication/renewal traffic in the automated suites is synthetic
or mocked. Separately, the owner entered sign-in details privately in the isolated
instance; the real-account results below are distinct from those suites. Existing
browser renewal verification remains recorded separately in
[the portal investigation](portal-investigation.md).

| Check | Local result |
| --- | --- |
| Existing parser/history client suite | 49 passed |
| HA flow, SRP/JWT, storage and lifecycle suite | 40 passed |
| Current HA storage/lifecycle smoke test | 1 passed |
| Compilation and whitespace validation | Passed |

The flow suite uses `pytest-homeassistant-custom-component==0.13.375`, which
currently pins **Home Assistant 2026.10.4**, on Python 3.14.6. It uses the real
flow manager, real temporary private storage and synthetic credentials. Recorder
setup is bypassed for flow tests, and initial entry setup is mocked where only
forms are under test. A separate integration setup test runs CSV sync with
corrupt optional credentials and checks the existing external statistic ID.
The suite also covers same-account reauthentication, one reload, disconnect,
failed disk writes, cancellation, restart/renewal persistence and credential
removal without ledger deletion.

A separate test runs against **Home Assistant 2026.12.1**, also on Python 3.14.6,
using real private files, current schemas/session helpers and runtime detach.
It substitutes an offline DNS resolver because a minimal HomeAssistant object
has not bootstrapped network/zeroconf. It makes no external requests. This is a
storage/lifecycle smoke test, not the full flow suite or a UI/production test.

The SRP tests exercise the library's real crypto helpers; JWT tests use generated
RSA keys and signed synthetic tokens, including wrong signatures/issuer/audience,
expiry and token-purpose failures. The upstream SRP library emits a non-failing
`datetime.utcnow()` deprecation warning on Python 3.14. Its published classifiers
only list support through Python 3.12; the checked paths work in these local
Python 3.14 tests, but upstream does not claim comprehensive newer-Python support.

CI now has separate existing-unit, HA-flow, and current-HA storage jobs. Run:

```sh
python -m unittest discover -s tests -v
# In a separate Python 3.14.6 virtual environment:
python -m pip install -r requirements-ha-test.txt
python -m pytest tests_ha -q
# In another separate Python 3.14.6 environment:
python -m pip install 'homeassistant==2026.12.1' 'pycognito==2024.5.1'
python -m unittest discover -s tests_latest -v
```

## Real-account isolated test (10 December 2026)

The owner privately completed the integration's initial sign-in form on a separate
Home Assistant 2026.12.1 / Python 3.14.6 instance. Its server listened only on
127.0.0.1:18123, with an independent configuration, database and storage directory.
No live configuration, statistics or credentials were copied into it. CSV import
confirmation was left off and no Octopus rate entity was selected.

A temporary startup check used the integration's runtime and credential-store APIs
inside the isolated process. It emitted only booleans, timestamps and a safe stage
name. Credential values, account/device identifiers, response bodies, raw network
captures and exception messages were not exported. The agent did not read the
private credential file contents. The helper is outside the repository and was
removed from the isolated configuration after the two successful checks.

| Check | First restart | Second restart |
| --- | --- | --- |
| One existing entry loaded without a new sign-in | Passed | Passed |
| Saved credential file had mode 0600 | Passed | Passed |
| Cached runtime session matched the private store | Passed | Passed |
| Forced GetTokensFromRefreshToken completed | Passed | Passed |
| New ID token differed from its predecessor | Passed | Passed |
| Renewed signature, issuer, audience, expiry and account binding verified | Passed | Passed |
| Renewed ID token read back through the private store | Passed | Passed |
| Renewed private file retained mode 0600 | Passed | Passed |
| Previously renewed file loaded unchanged before the next renewal | N/A | Passed |

The refresh-token value did not change during either renewal. This proves renewal
and persistence for the observed account/session; it does not establish that the
service always rotates refresh tokens. Rotation and revoked-session behavior
remain covered by synthetic tests. The forced renewals did not wait for natural
ID-token expiry or the refresh token's long-term lifetime. No account security
settings were changed, no other session was signed out, and account-specific MFA
or remembered-device variants were not separately exercised by this test.

The UI sign-in, two successful real renewals and recovery across process restarts
are now proven in isolation. Automatic history downloads, device discovery,
backfill and ingestion remain unconnected; this test did not exercise the history
endpoints through the new HA session. Their energy-field validation, scheduling,
long-term session behavior and production backup handling remain unfinished.
No production release or live installation update is implied by these results.

## Live source deployment (10 December 2026)

The owner explicitly authorized the live update after the isolated test. An
encrypted Home Assistant manual backup completed with settings, history and the
installed apps included; the owner saved the recovery kit privately beforehand.
The recovery key was not copied into deployment code, reports or commits.

The deployed source is commit `0cbcb2f500253f478f2f10cd9537b6651d7d1f6a` on
`v0.3/octopus-rate-recovery`. The Marketplace offered the older recorded snapshot,
so this was a manual source deployment, without changing main, publishing a
release or opening another PR. Browser file transfers stalled after three files;
the existing File editor command tool then completed the source update. It fetched
the exact commit archive over HTTPS, checked all 11 source files against locally
verified SHA-256 values, compiled Python and parsed JSON before writing, replaced
only the integration's source files, and verified their hashes again afterward.
No archive paths outside that explicit source-file list were extracted.

The deployment check opened Recorder in read-only mode and compared only this
integration's series counts, bounds and latest cumulative values. The ledger's
bytes were compared by hash. It did not export account/device IDs, private storage
contents, credentials or raw network captures. The source update preserved the
statistics and ledger; after the Home Assistant restart the same checks passed
again. Home Assistant's configuration check also passed before restart.

The existing entry loaded and displayed the new portal connection options. Both
existing import checkboxes and the existing Octopus rates event selection were
retained, and the event was available after startup. No statistic was removed,
renamed, adjusted or re-created by the deployment operation. No manual sync,
charging control or Octopus control was invoked. Existing schedules remain active.

The manifest still displays version `0.2.0`, and Marketplace retains its older
installation reference. The verified source commit identifies this development
snapshot. A Marketplace reinstall from the default branch can replace the manually
deployed files; it must not be treated as an upgrade to this snapshot.

The owner subsequently completed live sign-in privately through the existing
entry. The check below records live initial authentication and history access.
The source-install and retention checks are not a full production acceptance or
restore rehearsal.

## Live connection check (10 December 2026)

The owner privately submitted the live sign-in form. It completed successfully,
and the existing integration entry stayed configured without a setup or
reauthentication error. One integration-owned session file was present with mode
0600 and an unexpired saved session.

A narrow check in File editor's existing local command environment used that
newly saved ID token in memory for one GET to the fixed HTTPS
`/api/ChargeLogs/DownloadData` endpoint. The charger selector came internally from
this integration's existing Recorder metadata. The request covered the previous
completed UTC day with the client's documented query names, ISO-8601 date bounds,
`M/d/yyyy` date format and `Europe/London` timezone. Redirects and environment
proxies were disabled, TLS verification stayed enabled, the response was bounded
to 8 MiB, and no automatic retry was made.

The endpoint returned **HTTP 200**, with an application/json body containing a
JSON string that parsed as CSV with multiple header columns. This confirms that
the portal accepted the newly saved HA session for the observed read-only export.
The check consumed the export in memory; it did not import it or write statistics,
CSV files or credentials. Tokens, account/device IDs, request query values and
CSV contents were not printed, included in command text or committed. It was a
transport/authentication check, not an energy-field or exported-row validation.

The check also verified the deployed source hashes, the unchanged statistics
ledger and the same existing historical energy series after sign-in. The live
entry remained configured when the check finished.

This request used a currently valid saved ID token through a small independent
HTTP check, rather than exercising the HA runtime's PortalClient. It deliberately
did not renew the session outside the runtime or modify its refresh token.
**No separate live renewal test was performed.** The two real renewals and restart
persistence checks in the isolated instance remain the renewal evidence. The
current build exposes no diagnostic action for forcing renewal in the running
live HA process. Long-term expiry, refresh-token rotation, account-specific MFA
variants, automatic history downloads and ingestion remain outstanding.

## Primary implementation references

- [Home Assistant config flows and reauthentication](https://contributors.home-assistant.io/core/integrations/reauth-reconfigure/)
- [HA 2026.10.4 flow/reload APIs](https://github.com/home-assistant/core/blob/2026.10.4/homeassistant/config_entries.py)
- [HA 2026.12.1 private Store and write-error behavior](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/helpers/storage.py)
- [HA atomic file writer](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/util/file.py)
- [HA current client-session ownership](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/helpers/aiohttp_client.py)
- [pycognito release metadata](https://pypi.org/project/pycognito/2024.5.1/), [SRP helpers](https://github.com/pvizeli/pycognito/blob/master/pycognito/aws_srp.py)
- [AWS challenge/session continuation](https://docs.aws.amazon.com/boto3/latest/reference/services/cognito-idp/client/respond_to_auth_challenge.html)
- [AWS device-confirmation requirements](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-device-tracking.html)
