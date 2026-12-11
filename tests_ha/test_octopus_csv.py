import copy,csv,io
from datetime import datetime,timedelta,timezone
from unittest.mock import patch
import pytest
from homeassistant.helpers.storage import Store
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry
import custom_components.myenergi_history as integration
from custom_components.myenergi_history.octopus_csv import HEADERS

UTC=timezone.utc
START=datetime(2026,12,8,13,tzinfo=UTC)


def fixture_csv(folder,peak=False):
    folder.mkdir(exist_ok=True);path=folder/'octopus-home-ev-synthetic.csv'
    out=io.StringIO();writer=csv.writer(out);writer.writerow(HEADERS)
    for i in range(2):
        price=.363918 if peak else .066;energy=2 if peak or i==0 else 0
        writer.writerow([1,.36*100,36,energy,energy*price*100,price*100,(START+i*timedelta(minutes=30)).isoformat(),(START+(i+1)*timedelta(minutes=30)).isoformat()])
    path.write_text(out.getvalue());return path.name


async def load(hass):return await Store(hass,1,'myenergi_history').async_load()


@pytest.mark.asyncio
async def test_real_import_preview_apply_and_replay_write_only_costs(hass,tmp_path):
    filename=fixture_csv(tmp_path/'myenergi_history')
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True});entry.add_to_hass(hass)
    original={'energy':{'123|'+START.isoformat():4},'rates':{(START+i*timedelta(minutes=30)).isoformat():.36 for i in range(2)},'manual_rates':{},'sessions':{}}
    await Store(hass,1,'myenergi_history').async_save(copy.deepcopy(original))
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        try:
            preview=await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename},blocking=True,return_response=True)
            assert preview['new_zappi_estimated_cost_gbp']==pytest.approx(.852)
            assert preview['source_ev_estimated_cost_gbp']==pytest.approx(.132)
            assert preview['matched_zappi_half_hours']==1 and preview['unmatched_zappi_half_hours']==1
            assert await load(hass)==original;add.assert_not_called()
            with pytest.raises(HomeAssistantError,match='Confirm the export'):
                await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename,'apply':True},blocking=True,return_response=True)
            result=await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename,'apply':True,'confirm_same_account':True},blocking=True,return_response=True)
            assert result['published_cost_series']==2
            saved=await load(hass);assert all(saved[k]==v for k,v in original.items())
            assert all(call.args[1]['unit_of_measurement']=='GBP' for call in add.call_args_list)
            assert {call.args[1]['statistic_id'] for call in add.call_args_list}=={'myenergi_history:zappi_123_estimated_cost','myenergi_history:zappi_123_octopus_ev_estimated_cost'}
            count=add.call_count
            replay=await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename,'apply':True,'confirm_same_account':True},blocking=True,return_response=True)
            assert replay['changed_records']==0 and add.call_count==count
            await hass.services.async_call('myenergi_history','sync',{},blocking=True)
            costs={call.args[1]['statistic_id']:call.args[2][-1]['sum'] for call in add.call_args_list if call.args[1]['unit_of_measurement']=='GBP'}
            assert costs['myenergi_history:zappi_123_estimated_cost']==pytest.approx(.852)
            assert costs['myenergi_history:zappi_123_octopus_ev_estimated_cost']==pytest.approx(.132)
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_peak_prices_charger_scope_and_manual_precedence(hass,tmp_path):
    filename=fixture_csv(tmp_path/'myenergi_history',peak=True)
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True});entry.add_to_hass(hass)
    original={'energy':{serial+'|'+START.isoformat():4 for serial in ('123','456')},'rates':{(START+i*timedelta(minutes=30)).isoformat():.066 for i in range(2)},'manual_rates':{START.isoformat():.05}}
    await Store(hass,1,'myenergi_history').async_save(copy.deepcopy(original))
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        try:
            with pytest.raises(HomeAssistantError,match='Select exactly one'):
                await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename},blocking=True,return_response=True)
            result=await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':filename,'charger_serial':'123','apply':True,'confirm_same_account':True},blocking=True,return_response=True)
            assert result['zappi_cost_change_gbp']>0  # Source peak prices cannot be flattened to cheap rates.
            assert result['new_zappi_estimated_cost_gbp']==pytest.approx(2*(.05+.363918))
            assert not any('zappi_456' in call.args[1]['statistic_id'] for call in add.call_args_list)
            assert (await load(hass))['manual_rates']==original['manual_rates']
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)


@pytest.mark.asyncio
async def test_invalid_file_and_path_leave_all_saved_data_unchanged(hass,tmp_path):
    filename=fixture_csv(tmp_path/'myenergi_history')
    path=tmp_path/'myenergi_history'/filename;path.write_text(path.read_text().replace('13.2','99'))
    entry=MockConfigEntry(domain='myenergi_history',data={'confirm_hourly_average':True,'allow_adjusted_rates':True});entry.add_to_hass(hass)
    original={'energy':{'123|'+START.isoformat():4},'rates':{}}
    await Store(hass,1,'myenergi_history').async_save(copy.deepcopy(original))
    with patch.object(integration,'async_add_external_statistics') as add:
        await integration.async_setup_entry(hass,entry)
        try:
            for name in (filename,'../'+filename):
                with pytest.raises(HomeAssistantError):
                    await hass.services.async_call('myenergi_history','import_octopus_ev_history',{'filename':name,'apply':True,'confirm_same_account':True},blocking=True,return_response=True)
            assert await load(hass)==original;add.assert_not_called()
        finally:
            await integration.async_unload_entry(hass,entry);await entry._async_process_on_unload(hass)
