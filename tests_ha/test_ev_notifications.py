"""Real notification delivery, deduplication, recovery and lifecycle without data writes."""
import copy
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components import persistent_notification as pn
from homeassistant.setup import async_setup_component
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

import custom_components.myenergi_history as integration
from custom_components.myenergi_history.ev_notifications import EVHistoryNotifications
from custom_components.myenergi_history.ev_status import EVStatusMonitor
from tests_ha.test_ev_status import NOW, data


@pytest.fixture
async def notifications(hass):
    assert await async_setup_component(hass, 'persistent_notification', {})
    current = {}
    def changed(kind, items):
        for key, value in items.items():
            if kind == pn.UpdateType.REMOVED:
                current.pop(key, None)
            else:
                current[key] = value
    unsubscribe = pn.async_register_callback(hass, changed)
    yield current
    unsubscribe()


@pytest.mark.asyncio
async def test_one_real_warning_changes_from_failure_to_stale_then_clears(hass, notifications, freezer):
    freezer.move_to(NOW)
    original = data(); ledger = copy.deepcopy(original)
    store = Store(hass, 1, 'myenergi_history'); await store.async_save(original)
    monitor = EVStatusMonitor(hass, 'synthetic-notification-entry', store, True)
    await monitor.async_initialize()
    with patch.object(store, 'async_load', new=AsyncMock(side_effect=lambda:copy.deepcopy(ledger))):
        notifier = EVHistoryNotifications(hass, 'synthetic-notification-entry', monitor)
        await notifier.async_start()
        try:
            assert not notifications
            pn.async_create(hass, 'Unrelated notification', notification_id='unrelated')
            ledger['octopus_ev_downloads']['status'] = 'deferred'
            await notifier.async_refresh()
            warning = notifications[notifier.notification_id]
            assert 'failed' in warning['title'] and 'connection' in warning['message']
            assert '2026-12-10' in warning['message']
            assert '123|' not in warning['message'] and 'synthetic-notification-entry' not in warning['message']
            await notifier.async_refresh()
            assert notifications[notifier.notification_id] is warning
            ledger['octopus_ev_downloads']['last_success'] = (NOW-timedelta(hours=25)).isoformat()
            await notifier.async_refresh()
            assert 'also overdue' in notifications[notifier.notification_id]['message']
            ledger['octopus_ev_downloads']['status'] = 'complete'
            await notifier.async_refresh()
            assert notifications[notifier.notification_id]['title'].endswith('is stale')
            ledger['octopus_ev_downloads']['last_success'] = NOW.isoformat()
            await notifier.async_refresh()
            assert set(notifications) == {'unrelated'}
            ledger['octopus_ev_downloads']['status'] = 'failed'
            await notifier.async_refresh()
            assert 'unsupported or invalid' in notifications[notifier.notification_id]['message']
            ledger['octopus_ev_downloads']['status'] = 'pending'
            await notifier.async_refresh()
            assert set(notifications) == {'unrelated'}
            await monitor.async_failure(); await notifier.async_refresh()
            assert notifier.notification_id in notifications
            monitor.enabled = False; await notifier.async_refresh()
            assert set(notifications) == {'unrelated'}
        finally:
            notifier.async_stop()
    assert await store.async_load() == original


@pytest.mark.asyncio
async def test_dismissed_warning_stays_dismissed_until_change_or_restart(hass, notifications, freezer):
    freezer.move_to(NOW)
    store = Store(hass, 1, 'myenergi_history'); await store.async_save(data())
    monitor = EVStatusMonitor(hass, 'synthetic-entry', store, True)
    await monitor.async_initialize(); await monitor.async_failure()
    first = EVHistoryNotifications(hass, 'synthetic-entry', monitor)
    await first.async_start()
    pn.async_dismiss(hass, first.notification_id)
    await first.async_refresh()
    assert not notifications
    first.async_stop()
    restarted_monitor = EVStatusMonitor(hass, 'synthetic-entry', store, True)
    await restarted_monitor.async_initialize()
    restarted = EVHistoryNotifications(hass, 'synthetic-entry', restarted_monitor)
    await restarted.async_start()
    try:
        assert restarted.notification_id == first.notification_id
        assert len(notifications) == 1
        await restarted_monitor.async_result(); await restarted.async_refresh()
        assert not notifications
        await restarted_monitor.async_failure(); await restarted.async_refresh()
        assert len(notifications) == 1
    finally:
        restarted.async_stop()


@pytest.mark.asyncio
async def test_minute_watchdog_detects_staleness_without_sensor_or_downloader(hass, notifications, freezer):
    freezer.move_to(NOW)
    store = Store(hass, 1, 'myenergi_history'); original = data(); await store.async_save(original)
    monitor = EVStatusMonitor(hass, 'synthetic-entry', store, True)
    await monitor.async_initialize()
    notifier = EVHistoryNotifications(hass, 'synthetic-entry', monitor)
    await notifier.async_start()
    assert not notifications
    future = NOW + timedelta(hours=25)
    freezer.move_to(future); async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert notifications[notifier.notification_id]['title'].endswith('is stale')
    notifier.async_stop(); notifier.async_stop()
    assert not notifications
    await notifier.async_refresh()
    assert not notifications and await store.async_load() == original


@pytest.mark.asyncio
async def test_reload_and_unload_own_only_this_notification_and_no_statistics(hass, notifications, freezer):
    freezer.move_to(NOW)
    store = Store(hass, 1, 'myenergi_history'); original = data(); await store.async_save(original)
    entry = MockConfigEntry(domain='myenergi_history', data={'confirm_hourly_average':True})
    entry.add_to_hass(hass)
    with patch.object(integration, 'async_add_external_statistics') as statistics:
        await integration.async_setup_entry(hass, entry)
        runtime = hass.data[integration._SYNC_RUNTIME][entry.entry_id]
        monitor = runtime['status_monitor']; monitor.enabled = True
        await monitor.async_failure(); await runtime['ev_notifications'].async_refresh()
        assert len(notifications) == 1
        await integration.async_unload_entry(hass, entry); await entry._async_process_on_unload(hass)
        assert not notifications
        await integration.async_setup_entry(hass, entry)
        runtime = hass.data[integration._SYNC_RUNTIME][entry.entry_id]
        runtime['status_monitor'].enabled = True
        await runtime['ev_notifications'].async_refresh()
        assert len(notifications) == 1
        await runtime['status_monitor'].async_result(); await runtime['ev_notifications'].async_refresh()
        assert not notifications
        assert await store.async_load() == original
        statistics.assert_not_called()
        await integration.async_unload_entry(hass, entry); await entry._async_process_on_unload(hass)
