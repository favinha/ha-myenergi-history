# Octopus EV download status and notifications — 0.3.0a7

The diagnostic sensor `sensor.octopus_ev_history_status` reads local download
history. It makes no provider requests and writes no imported energy, prices or
statistics. The sensor polls locally once a minute, so warnings appear even if
the downloader stops sending updates. Its stable unique identity follows the
integration entry, with no account or meter identifiers in its attributes.

Add the [stock Markdown card](../examples/octopus-ev-status-card.yaml) to a dashboard.
If HA assigned a different entity ID, select the actual status sensor in the
card template. No custom frontend card or charging-control action is required.
The card shows the latest complete UK day, last successful check, last attempt
and a plain-language explanation.

| Status | Meaning |
|---|---|
| Up to date | Complete recent history exists and a successful check is recent. |
| Waiting for supplier | Octopus has not supplied a whole requested day, or the first download is pending. Prior prices are retained. |
| Stale | The newest complete UK day is more than three calendar days behind, or no successful check has completed for over 24 elapsed hours. |
| Failed | A connection, configuration, unsupported-response or local status-storage problem occurred. Existing history is retained. |
| Disabled | Automatic EV downloads are off; the latest available coverage remains visible. |
| Status unavailable | The entity/integration is unavailable; the card explicitly shows a warning. |

A complete day requires every distinct half-hour: 46, 48 or 50 across UK clock
changes. Partial newer coverage is never advertised as a complete downloaded day.
The usual one- or two-day supplier delay is allowed; the thresholds are independent
of HA's configured timezone. A newly enabled source gets up to 24 hours for its
first successful check. A failure takes priority over the stale state, and the card
also flags overdue data when both conditions apply.

Connection and malformed-response failures remain distinct from a valid but
incomplete supplier day. Configuration failures that happen before a provider
request are retained in a separate small local status store; they survive a
restart and clear after a valid applied check. Preview actions do not change the
recorded automatic health. The existing price ledger is not used to save these
extra diagnostics. A successful check may refresh an older day; the latest complete
history date does not move backwards.

The sensor has no unit or statistics state class. It does not create another
charging-energy or cost series. Existing external statistic IDs/timestamps,
manual prices, energy corrections, sessions and Energy preferences are preserved.
This addition does not change the automatic recovery schedule or authentication.

## Home Assistant notifications

Failed or stale automatic EV downloads produce one persistent notification in
Home Assistant's notification panel. It names the problem and latest complete UK
day, without account/device identifiers or raw provider errors. Failure and stale
warnings share one entry-specific notification ID: a failure that recovers while
data is still overdue becomes a stale warning, rather than disappearing early.
The notification clears when neither warning remains, or automatic EV downloads
are disabled. Waiting for supplier data within the existing grace periods is not
an alert. Recovery does not create a separate success notification.

A local watchdog evaluates the same health as the card once a minute, even when
the diagnostic sensor is disabled or the downloader stops updating. It contacts
no provider and writes no imported ledger or statistics. Warnings are evaluated
at integration setup and within a minute of later changes. A restart recreates a
warning if the underlying problem remains. Reload/unload cancels the watchdog
and removes only this integration entry's notification.

Unchanged warning content is not republished every minute. If you dismiss it
manually, it stays dismissed until its warning content changes, a new incident
occurs after recovery, or the integration reloads/restarts. Other Home Assistant
notifications are untouched. These are frontend persistent notifications, not
mobile push, email or SMS. No additional automation configuration is needed.

Uses Home Assistant's [persistent notification integration](https://www.home-assistant.io/integrations/persistent_notification/)
with a stable notification ID and targeted dismissal.

## Validation

The full local suite passes **220 checks**: 81 pure/parser/transport checks,
137 HA fixture checks and two HA 2026.12.1 storage/lifecycle checks. Status tests
cover exact deadline boundaries, normal supplier lag, UK clock changes, partial
coverage, simultaneous failure/staleness, disabled/unavailable states, redaction,
storage errors, a real registered sensor, reload identity and no statistic writes.

Real isolated HA 2026.12.1 exercises the sensor and card template through healthy,
waiting, connection failure, invalid response, configuration failure, stale and
disabled scenarios. These are synthetic diagnostic views; the original price
ledger is never changed. Restart persistence and recovery are checked against
real Recorder, and the browser preview confirms the stock card renders. Private
reports retain the instance-specific preservation and deployment evidence.

Notification tests use Home Assistant's real notification dispatcher and exercise
failure/stale transitions, simultaneous failure and staleness, recovery, normal
supplier waiting, disabled downloads, duplicate suppression, manual dismissal,
restart recreation, watchdog operation without a sensor and unload cleanup.
They assert unrelated notifications, imported prices and statistics are retained.

Entity implementation follows Home Assistant's [sensor entity](https://contributors.home-assistant.io/core/entities/sensor/)
and [config-entry platform lifecycle](https://contributors.home-assistant.io/core/integrations/config-entries/) interfaces.
