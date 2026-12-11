"""CSV settings plus optional private portal sign-in and reauthentication."""
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.selector import (
    EntitySelector, EntitySelectorConfig, SelectSelector, SelectSelectorConfig,
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .auth import InvalidCode, LoginChallenge, UnsupportedSignIn, answer_challenge, sign_in
from .credentials import REF, CredentialStorageError, async_replace_credentials, credential_store
from .portal import PortalAuthError, PortalError, PortalRateLimitError

DOMAIN = 'myenergi_history'
_SETTING_KEYS = ('confirm_hourly_average', 'allow_adjusted_rates', 'octopus_rate_entity', 'automatic_downloads', 'usage_csv_timezone', 'automatic_rate_recovery', 'automatic_octopus_ev_history')


def schema(defaults, *, options=False):
    fields = {vol.Required('confirm_hourly_average', default=defaults.get('confirm_hourly_average', False)): bool,
              vol.Required('allow_adjusted_rates', default=defaults.get('allow_adjusted_rates', False)): bool}
    key = 'octopus_rate_entity'
    fields[vol.Optional(key, **({'description': {'suggested_value': defaults[key]}} if defaults.get(key) else {}))] = EntitySelector(
        EntitySelectorConfig(domain='event', integration='octopus_energy'))
    fields[vol.Optional('automatic_downloads', default=defaults.get('automatic_downloads', False))] = bool
    fields[vol.Optional('automatic_rate_recovery', default=defaults.get('automatic_rate_recovery', False))] = bool
    fields[vol.Optional('automatic_octopus_ev_history', default=defaults.get('automatic_octopus_ev_history', False))] = bool
    fields[vol.Optional('usage_csv_timezone', default=defaults.get('usage_csv_timezone', 'Europe/London' if options else 'UTC'))] = SelectSelector(
        SelectSelectorConfig(options=['UTC', 'Europe/London'], translation_key='usage_csv_timezone'))
    if options:
        fields[vol.Required('portal_action', default='keep')] = SelectSelector(
            SelectSelectorConfig(options=['keep', 'connect', 'disconnect'], translation_key='portal_action'))
    else:
        fields[vol.Optional('connect_portal', default=False)] = bool
    return vol.Schema(fields)


def login_schema():
    # No submitted password/username defaults, including after a failed attempt.
    return vol.Schema({vol.Required('username'): TextSelector(TextSelectorConfig(autocomplete='username')),
                       vol.Required('password'): TextSelector(TextSelectorConfig(
                           type=TextSelectorType.PASSWORD, autocomplete='current-password'))})


class PortalLogin:
    _challenge = None

    def _previous_reference(self):
        if isinstance(self, config_entries.OptionsFlow):
            entry = self.config_entry
        elif self.source == config_entries.SOURCE_REAUTH:
            entry = self._get_reauth_entry()
        else:
            return None
        return {**entry.data, **entry.options}.get(REF)

    async def _finish_portal(self, session):
        previous = self._previous_reference()
        if previous:
            subject, _ = await credential_store(self.hass, previous).async_load()
            if subject is None or subject != session.subject:
                return self.async_show_form(step_id='portal_login', data_schema=login_schema(),
                                            errors={'base': 'wrong_account'})
        reference = await async_replace_credentials(self.hass, session, previous)
        if isinstance(self, config_entries.OptionsFlow):
            return self.async_create_entry(title='', data={**self._settings, REF: reference})
        if self.source == config_entries.SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            return self.async_update_reload_and_abort(entry, options={**entry.options, REF: reference})
        return self.async_create_entry(title='myenergi Historical Energy', data={**self._settings, REF: reference})

    async def _login_result(self, result):
        if isinstance(result, LoginChallenge):
            self._challenge = result
            return await self.async_step_portal_mfa()
        self._challenge = None
        return await self._finish_portal(result)

    async def async_step_portal_login(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                result = await self.hass.async_add_executor_job(sign_in, user_input['username'], user_input['password'])
                return await self._login_result(result)
            except UnsupportedSignIn:
                errors['base'] = 'unsupported_auth'
            except PortalRateLimitError:
                errors['base'] = 'rate_limited'
            except PortalAuthError:
                errors['base'] = 'invalid_auth'
            except CredentialStorageError:
                self._challenge = None
                return self.async_show_form(step_id='portal_login', data_schema=login_schema(),
                                            errors={'base': 'storage_error'})
            except PortalError:
                errors['base'] = 'cannot_connect'
        self._challenge = None
        return self.async_show_form(step_id='portal_login', data_schema=login_schema(), errors=errors)

    async def async_step_portal_mfa(self, user_input=None):
        if self._challenge is None:
            return await self.async_step_portal_login()
        errors = {}
        if user_input is not None:
            try:
                result = await self.hass.async_add_executor_job(answer_challenge, self._challenge, user_input['code'])
                return await self._login_result(result)
            except InvalidCode:
                errors['base'] = 'invalid_code'
            except PortalRateLimitError:
                errors['base'] = 'rate_limited'
            except UnsupportedSignIn:
                self._challenge = None
                return self.async_show_form(step_id='portal_login', data_schema=login_schema(),
                                            errors={'base': 'unsupported_auth'})
            except PortalAuthError:
                self._challenge = None
                return self.async_show_form(step_id='portal_login', data_schema=login_schema(),
                                            errors={'base': 'invalid_auth'})
            except CredentialStorageError:
                self._challenge = None
                return self.async_show_form(step_id='portal_login', data_schema=login_schema(),
                                            errors={'base': 'storage_error'})
            except PortalError:
                errors['base'] = 'cannot_connect'
        return self.async_show_form(step_id='portal_mfa', errors=errors, data_schema=vol.Schema({
            vol.Required('code'): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD,
                                                                autocomplete='one-time-code'))}))


class ConfigFlow(PortalLogin, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            if user_input.get('automatic_octopus_ev_history') and not all(user_input.get(k) for k in ('confirm_hourly_average', 'allow_adjusted_rates', 'octopus_rate_entity')):
                return self.async_show_form(step_id='user', data_schema=schema(user_input), errors={'base': 'confirm_octopus_ev'})
            if user_input.get('automatic_downloads') and not user_input.get('confirm_hourly_average'):
                return self.async_show_form(step_id='user', data_schema=schema(user_input),
                                            errors={'base': 'confirm_energy'})
            self._settings = {key: user_input[key] for key in _SETTING_KEYS if key in user_input}
            if user_input.get('connect_portal') or user_input.get('automatic_downloads'):
                return await self.async_step_portal_login()
            return self.async_create_entry(title='myenergi Historical Energy', data=self._settings)
        return self.async_show_form(step_id='user', data_schema=schema({}))

    async def async_step_import(self, user_input):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title='myenergi Historical Energy', data=user_input)

    async def async_step_reauth(self, entry_data):
        self._challenge = None
        return await self.async_step_portal_login()

    @staticmethod
    def async_get_options_flow(config_entry):
        return OptionsFlow()


class OptionsFlow(PortalLogin, config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        current = {**self.config_entry.data, **self.config_entry.options}
        errors = {}
        if user_input is not None:
            if user_input.get('automatic_octopus_ev_history') and not all(user_input.get(k) for k in ('confirm_hourly_average', 'allow_adjusted_rates', 'octopus_rate_entity')):
                return self.async_show_form(step_id='init', data_schema=schema({**current, **user_input}, options=True), errors={'base': 'confirm_octopus_ev'})
            if user_input.get('automatic_downloads') and not user_input.get('confirm_hourly_average'):
                return self.async_show_form(step_id='init', data_schema=schema({**current, **user_input}, options=True),
                                            errors={'base': 'confirm_energy'})
            self._settings = {key: user_input[key] for key in _SETTING_KEYS if key in user_input}
            action = user_input.get('portal_action', 'keep')
            self._settings['octopus_rate_entity'] = user_input.get('octopus_rate_entity')
            if action == 'connect' or (self._settings.get('automatic_downloads') and not current.get(REF) and action != 'disconnect'):
                return await self.async_step_portal_login()
            reference = current.get(REF)
            if action == 'disconnect':
                try:
                    if reference:
                        await credential_store(self.hass, reference).async_remove()
                    reference = None
                    self._settings['automatic_downloads'] = False
                except CredentialStorageError:
                    errors['base'] = 'storage_error'
            if not errors:
                return self.async_create_entry(title='', data={**self._settings, REF: reference})
        return self.async_show_form(step_id='init', data_schema=schema(current, options=True), errors=errors)
