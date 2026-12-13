"""Local download warnings, independent of whether the diagnostic sensor is enabled."""
from datetime import datetime, timedelta, timezone

from homeassistant.components import persistent_notification
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_interval


class EVHistoryNotifications:
    def __init__(self, hass, entry_id, monitor):
        self.hass, self.monitor = hass, monitor
        self.notification_id = 'myenergi_history_ev_download_' + entry_id
        self._previous = object()
        self._cancel = None
        self._stopped = False

    async def async_start(self):
        await self.async_refresh()
        self._cancel = async_track_time_interval(
            self.hass, self.async_refresh, timedelta(minutes=1))

    async def async_refresh(self, now=None):
        if self._stopped:
            return
        result = await self.monitor.async_snapshot(now or datetime.now(timezone.utc))
        if self._stopped:
            return
        warning = None
        if result['failed'] or result['stale']:
            title = ('Octopus EV history download failed' if result['failed'] else
                     'Octopus EV history is stale')
            message = result['message']
            if result['failed'] and result['stale']:
                message += ' Downloaded history or its last successful check is also overdue.'
            latest = result['latest_complete_day'] or 'None yet'
            message += ('\n\nLatest complete UK day: ' + latest +
                        '\n\nExisting charging history is retained. This notification clears '
                        'automatically when the failure and stale-data warnings have cleared.')
            warning = (title, message)
        # Omit changing attempt timestamps: unchanged warnings must not be recreated
        # every minute, including after the user has dismissed one manually.
        if warning == self._previous:
            return
        if warning is None:
            persistent_notification.async_dismiss(self.hass, self.notification_id)
        else:
            persistent_notification.async_create(
                self.hass, warning[1], title=warning[0], notification_id=self.notification_id)
        self._previous = warning

    @callback
    def async_stop(self):
        self._stopped = True
        if self._cancel is not None:
            self._cancel()
            self._cancel = None
        persistent_notification.async_dismiss(self.hass, self.notification_id)
