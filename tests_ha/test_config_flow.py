from unittest.mock import patch
import time
import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import TextSelectorType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.myenergi_history import auth
from custom_components.myenergi_history.credentials import REF, credential_store
from custom_components.myenergi_history.portal import CognitoTokens, PortalAuthError

DOMAIN = 'myenergi_history'
SETTINGS = {'confirm_hourly_average': True, 'allow_adjusted_rates': False, 'automatic_downloads': False, 'usage_csv_timezone': 'UTC', 'automatic_rate_recovery': False, 'automatic_octopus_ev_history': False}
PASSWORD = 'synthetic-password-never-save'

def session(subject='synthetic-account-a'):
    return auth.PortalSession(subject, CognitoTokens('synthetic-id', 'synthetic-refresh', time.time()+3600))

async def start(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={'source': 'user'})
    assert result['step_id'] == 'user'
    return await hass.config_entries.flow.async_configure(result['flow_id'], {**SETTINGS, 'connect_portal': True})

async def test_manual_configuration_still_needs_no_credentials(hass, no_setup):
    with patch('custom_components.myenergi_history.config_flow.sign_in') as login:
        result = await hass.config_entries.flow.async_init(DOMAIN, context={'source': 'user'})
        result = await hass.config_entries.flow.async_configure(result['flow_id'], SETTINGS)
        assert result['type'] == FlowResultType.CREATE_ENTRY
        assert result['data'] == SETTINGS
        login.assert_not_called()

async def test_private_initial_sign_in(hass, no_setup):
    result = await start(hass)
    assert result['step_id'] == 'portal_login'
    selector = result['data_schema'].schema['password']
    assert selector.config['type'] == TextSelectorType.PASSWORD
    with patch('custom_components.myenergi_history.config_flow.sign_in', return_value=session()) as login:
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'username': 'synthetic@example.test', 'password': PASSWORD})
    assert result['type'] == FlowResultType.CREATE_ENTRY
    assert set(result['data']) == {*SETTINGS, REF}
    assert PASSWORD not in repr(result)
    assert 'synthetic@example.test' not in repr(result)
    subject, tokens = await credential_store(hass, result['data'][REF]).async_load()
    assert subject == 'synthetic-account-a'
    assert tokens.refresh_token == 'synthetic-refresh'
    login.assert_called_once_with('synthetic@example.test', PASSWORD)

async def test_failed_login_does_not_save_or_echo_password(hass):
    result = await start(hass)
    with patch('custom_components.myenergi_history.config_flow.sign_in', side_effect=PortalAuthError('safe')):
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'username': 'synthetic@example.test', 'password': PASSWORD})
    assert result['errors'] == {'base': 'invalid_auth'}
    assert PASSWORD not in repr(result)
    assert not list(__import__('pathlib').Path(hass.config.path('.storage')).glob('myenergi_history.auth.*'))
    password_key = next(k for k in result['data_schema'].schema if str(k) == 'password')
    assert password_key.default is __import__('voluptuous').UNDEFINED
    hass.config_entries.flow.async_abort(result['flow_id'])

async def test_mfa_uses_only_transient_challenge_and_code(hass, no_setup):
    challenge = auth.LoginChallenge('SOFTWARE_TOKEN_MFA', 'synthetic-canonical', 'synthetic-challenge', time.time()+180)
    result = await start(hass)
    with patch('custom_components.myenergi_history.config_flow.sign_in', return_value=challenge):
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'username': 'synthetic@example.test', 'password': PASSWORD})
    assert result['step_id'] == 'portal_mfa'
    handler = hass.config_entries.flow._progress[result['flow_id']]
    assert PASSWORD not in repr(vars(handler))
    with patch('custom_components.myenergi_history.config_flow.answer_challenge', return_value=session()) as answer:
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'code': '012345'})
    answer.assert_called_once_with(challenge, '012345')
    assert result['type'] == FlowResultType.CREATE_ENTRY
    assert '012345' not in repr(result)
    assert handler._challenge is None

async def test_options_keep_connection_and_settings(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=SETTINGS, options={})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch('homeassistant.config_entries.ConfigEntries.async_reload', return_value=True) as reload:
        result = await hass.config_entries.options.async_configure(result['flow_id'], {**SETTINGS, 'portal_action':'keep'})
        await hass.async_block_till_done()
    assert result['type'] == FlowResultType.CREATE_ENTRY
    assert entry.options[REF] is None
    assert entry.options['confirm_hourly_average']
    assert reload.call_count == 1

async def test_connect_existing_entry_then_disconnect_keeps_ledger(hass):
    from pathlib import Path
    ledger = Path(hass.config.path('.storage', DOMAIN))
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('synthetic-existing-statistics-ledger')
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data=SETTINGS)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result['flow_id'], {**SETTINGS,'portal_action':'connect'})
    with patch('custom_components.myenergi_history.config_flow.sign_in', return_value=session()), patch('homeassistant.config_entries.ConfigEntries.async_reload', return_value=True):
        result = await hass.config_entries.options.async_configure(result['flow_id'], {'username':'synthetic@example.test','password':PASSWORD})
        await hass.async_block_till_done()
    reference = entry.options[REF]
    store = credential_store(hass, reference)
    assert (await store.async_load())[1] is not None
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch('homeassistant.config_entries.ConfigEntries.async_reload', return_value=True):
        await hass.config_entries.options.async_configure(result['flow_id'], {**SETTINGS,'portal_action':'disconnect'})
        await hass.async_block_till_done()
    assert entry.options[REF] is None
    assert not store._path.exists()
    assert ledger.read_text() == 'synthetic-existing-statistics-ledger'

async def test_reauth_rejects_different_account_then_updates_existing(hass):
    from custom_components.myenergi_history.credentials import async_replace_credentials
    old = await async_replace_credentials(hass, session())
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={**SETTINGS,REF:old})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={'source':'reauth','entry_id':entry.entry_id}, data=dict(entry.data))
    with patch('custom_components.myenergi_history.config_flow.sign_in', return_value=session('synthetic-account-b')):
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'username':'wrong@example.test','password':PASSWORD})
    assert result['errors'] == {'base':'wrong_account'}
    assert (await credential_store(hass, old).async_load())[0] == 'synthetic-account-a'
    with patch('custom_components.myenergi_history.config_flow.sign_in', return_value=session()), patch('homeassistant.config_entries.ConfigEntries.async_reload', return_value=True) as reload:
        result = await hass.config_entries.flow.async_configure(result['flow_id'], {'username':'synthetic@example.test','password':PASSWORD})
        await hass.async_block_till_done()
    assert result['reason'] == 'reauth_successful'
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert entry.options[REF] != old
    assert not credential_store(hass, old)._path.exists()
    assert reload.call_count == 1

async def test_storage_failure_does_not_create_entry_or_echo_credentials(hass, no_setup):
    from custom_components.myenergi_history.credentials import CredentialStorageError
    result=await start(hass)
    with patch('custom_components.myenergi_history.config_flow.sign_in',return_value=session()), patch('custom_components.myenergi_history.config_flow.async_replace_credentials',side_effect=CredentialStorageError('safe')):
        result=await hass.config_entries.flow.async_configure(result['flow_id'],{'username':'synthetic@example.test','password':PASSWORD})
    assert result['errors']=={'base':'storage_error'}
    assert not hass.config_entries.async_entries(DOMAIN)
    assert PASSWORD not in repr(result)
    hass.config_entries.flow.async_abort(result['flow_id'])

async def test_cancel_mfa_stores_nothing(hass):
    result=await start(hass)
    challenge=auth.LoginChallenge('SMS_MFA','synthetic-user','synthetic-session',time.time()+180)
    with patch('custom_components.myenergi_history.config_flow.sign_in',return_value=challenge):
        result=await hass.config_entries.flow.async_configure(result['flow_id'],{'username':'synthetic@example.test','password':PASSWORD})
    hass.config_entries.flow.async_abort(result['flow_id'])
    from pathlib import Path
    assert not list(Path(hass.config.path('.storage')).glob('myenergi_history.auth.*'))

async def test_options_can_clear_original_tariff_selection(hass):
    entry=MockConfigEntry(domain=DOMAIN,unique_id=DOMAIN,data={**SETTINGS,'octopus_rate_entity':'event.synthetic_previous_day_rates'})
    entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    with patch('homeassistant.config_entries.ConfigEntries.async_reload',return_value=True):
        await hass.config_entries.options.async_configure(result['flow_id'],{**SETTINGS,'portal_action':'keep'})
        await hass.async_block_till_done()
    assert {**entry.data,**entry.options}['octopus_rate_entity'] is None

async def test_automatic_downloads_require_energy_confirmation(hass):
    result=await hass.config_entries.flow.async_init(DOMAIN,context={'source':'user'})
    result=await hass.config_entries.flow.async_configure(result['flow_id'],{**SETTINGS,'automatic_downloads':True,'confirm_hourly_average':False})
    assert result['step_id']=='user' and result['errors']=={'base':'confirm_energy'}
    hass.config_entries.flow.async_abort(result['flow_id'])

async def test_automatic_downloads_route_to_private_login(hass):
    result=await hass.config_entries.flow.async_init(DOMAIN,context={'source':'user'})
    result=await hass.config_entries.flow.async_configure(result['flow_id'],{**SETTINGS,'automatic_downloads':True})
    assert result['step_id']=='portal_login'
    hass.config_entries.flow.async_abort(result['flow_id'])

async def test_existing_csv_entry_enabling_downloads_needs_private_login(hass):
    entry=MockConfigEntry(domain=DOMAIN,unique_id=DOMAIN,data=SETTINGS)
    entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    result=await hass.config_entries.options.async_configure(result['flow_id'],{**SETTINGS,'automatic_downloads':True,'portal_action':'keep'})
    assert result['step_id']=='portal_login'
    hass.config_entries.options.async_abort(result['flow_id'])

async def test_disconnect_disables_downloads_and_preserves_other_options(hass):
    from custom_components.myenergi_history.credentials import async_replace_credentials
    reference=await async_replace_credentials(hass,session())
    entry=MockConfigEntry(domain=DOMAIN,unique_id=DOMAIN,data={**SETTINGS,REF:reference,'automatic_downloads':True})
    entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    with patch('homeassistant.config_entries.ConfigEntries.async_reload',return_value=True):
        await hass.config_entries.options.async_configure(result['flow_id'],{**SETTINGS,'automatic_downloads':True,'portal_action':'disconnect'})
        await hass.async_block_till_done()
    assert entry.options[REF] is None and entry.options['automatic_downloads'] is False
    assert entry.options['confirm_hourly_average'] is True

async def test_new_csv_entries_use_utc_and_existing_entries_keep_legacy_default(hass):
    entry=MockConfigEntry(domain=DOMAIN,unique_id=DOMAIN,data={'confirm_hourly_average':True,'allow_adjusted_rates':False})
    entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    with patch('homeassistant.config_entries.ConfigEntries.async_reload',return_value=True):
        await hass.config_entries.options.async_configure(result['flow_id'],{'confirm_hourly_average':True,'allow_adjusted_rates':False,'portal_action':'keep'})
        await hass.async_block_till_done()
    assert entry.options['usage_csv_timezone']=='Europe/London'
    from custom_components.myenergi_history.config_flow import schema
    assert schema({})({'confirm_hourly_average':True,'allow_adjusted_rates':False})['usage_csv_timezone']=='UTC'
