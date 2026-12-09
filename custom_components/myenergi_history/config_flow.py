"""Single household configuration, no credentials requested in this build."""
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

DOMAIN = 'myenergi_history'

def schema(defaults):
    fields = {vol.Required('confirm_hourly_average', default=defaults.get('confirm_hourly_average',False)):bool,
              vol.Required('allow_adjusted_rates', default=defaults.get('allow_adjusted_rates',False)):bool}
    key = 'octopus_rate_entity'
    fields[vol.Optional(key, **({'default':defaults[key]} if defaults.get(key) else {}))] = EntitySelector(EntitySelectorConfig(domain='event', integration='octopus_energy'))
    return vol.Schema(fields)

class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            return self.async_create_entry(title='myenergi Historical Energy',data=user_input)
        return self.async_show_form(step_id='user',data_schema=schema({}))

    async def async_step_import(self, user_input):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title='myenergi Historical Energy',data=user_input)

    @staticmethod
    def async_get_options_flow(config_entry):
        return OptionsFlow()

class OptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self,user_input=None):
        if user_input is not None:
            return self.async_create_entry(title='',data=user_input)
        return self.async_show_form(step_id='init',data_schema=schema(self.config_entry.options or self.config_entry.data))
