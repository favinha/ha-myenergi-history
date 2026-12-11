# Octopus EV download status — 0.3.0a6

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

## Validation

The full local suite passes **216 checks**: 81 pure/parser/transport checks,
133 HA fixture checks and two HA 2026.12.1 storage/lifecycle checks. Status tests
cover exact deadline boundaries, normal supplier lag, UK clock changes, partial
coverage, simultaneous failure/staleness, disabled/unavailable states, redaction,
storage errors, a real registered sensor, reload identity and no statistic writes.

Real isolated HA 2026.12.1 exercises the sensor and card template through healthy,
waiting, connection failure, invalid response, configuration failure, stale and
disabled scenarios. These are synthetic diagnostic views; the original price
ledger is never changed. Restart persistence and recovery are checked against
real Recorder, and the browser preview confirms the stock card renders. Private
reports retain the instance-specific preservation and deployment evidence.

Entity implementation follows Home Assistant's [sensor entity](https://contributors.home-assistant.io/core/entities/sensor/)
and [config-entry platform lifecycle](https://contributors.home-assistant.io/core/integrations/config-entries/) interfaces.
