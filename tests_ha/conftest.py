"""Real HA flow manager and real token files, with no Recorder or network setup."""
from unittest.mock import AsyncMock, patch
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.config_entries import ConfigEntries

# Capture before the HA harness replaces general storage with an in-memory fake.
_REAL_WRITE = Store._async_write_data
_REAL_REMOVE = Store.async_remove
_REAL_LOAD = Store._async_load
_REAL_FORWARD = ConfigEntries.async_forward_entry_setups
_REAL_UNLOAD = ConfigEntries.async_unload_platforms

class DiskStore(Store):
    _async_write_data = _REAL_WRITE
    async_remove = _REAL_REMOVE
    _async_load = _REAL_LOAD

@pytest.fixture
def hass_config_dir(tmp_path):
    return str(tmp_path)

@pytest.fixture(autouse=True)
def custom_integration(enable_custom_integrations, hass_storage):
    with patch('homeassistant.config_entries.ConfigEntries.async_forward_entry_setups', new_callable=AsyncMock), patch('homeassistant.config_entries.ConfigEntries.async_unload_platforms', new_callable=AsyncMock, return_value=True), patch('homeassistant.setup._async_process_dependencies', new_callable=AsyncMock, return_value=[]), patch('custom_components.myenergi_history.credentials.Store', DiskStore), patch('custom_components.myenergi_history.downloads.Store', DiskStore):
        yield

@pytest.fixture
def no_setup():
    with patch('homeassistant.config_entries.ConfigEntries.async_setup', new_callable=AsyncMock, return_value=True):
        yield

@pytest.fixture
def real_sensor_platform(custom_integration):
    with patch('homeassistant.config_entries.ConfigEntries.async_forward_entry_setups', _REAL_FORWARD), patch('homeassistant.config_entries.ConfigEntries.async_unload_platforms', _REAL_UNLOAD):
        yield
