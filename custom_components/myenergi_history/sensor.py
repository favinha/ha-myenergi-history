"""Read-only diagnostic status. Polling reads local stores and never contacts Octopus."""
from datetime import datetime, timedelta, timezone

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory

SCAN_INTERVAL = timedelta(minutes=1)
ICONS = {'up_to_date': 'mdi:check-circle', 'waiting_for_supplier': 'mdi:clock-outline',
         'stale': 'mdi:clock-alert', 'failed': 'mdi:alert-circle', 'disabled': 'mdi:pause-circle'}


async def async_setup_entry(hass, entry, async_add_entities):
    monitor = hass.data['myenergi_history.sync_runtime'][entry.entry_id]['status_monitor']
    async_add_entities([EVHistoryStatus(entry.entry_id, monitor)], update_before_add=True)


class EVHistoryStatus(SensorEntity):
    _attr_name = 'Octopus EV history status'
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(ICONS)
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = 'octopus_ev_history_status'
    _attr_should_poll = True

    def __init__(self, entry_id, monitor):
        self._attr_unique_id = entry_id + '_octopus_ev_history_status'
        self.monitor = monitor

    async def async_update(self):
        result = await self.monitor.async_snapshot(datetime.now(timezone.utc))
        self._attr_native_value = result.pop('state')
        self._attr_icon = ICONS[self._attr_native_value]
        self._attr_extra_state_attributes = result
