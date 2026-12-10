"""Synthetic schema, units, DST and historical-preservation checks."""
import importlib
import pathlib
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

PACKAGE='history_unit_package'
if PACKAGE not in sys.modules:
    package=types.ModuleType(PACKAGE)
    package.__path__=[str(pathlib.Path(__file__).parents[1]/'custom_components/myenergi_history')]
    sys.modules[PACKAGE]=package
history=importlib.import_module(PACKAGE+'.history')
core=importlib.import_module(PACKAGE+'.core')
PortalError=importlib.import_module(PACKAGE+'.portal').PortalError
UTC=timezone.utc
DAY=datetime(2026,12,7,tzinfo=UTC)


def inventory():
    return {'status':True,'content':{'hubs':[{'hub':{'id':'synthetic-hub'},'deviceIds':['synthetic-device']}],
        'devices':[{'device':{'id':'synthetic-device','deviceType':'zappi','serialNumber':'123','timeZoneRegion':'Europe/London'}}]}}


def row(hour=0,**values):
    return dict(yr=2026,mon=12,dom=7,hr=hour,**values)


class TestHistory(unittest.TestCase):
    def parse(self,rows,**kwargs):
        return history.parse_hourly({'U123':rows},('123',),DAY,kwargs.get('start',DAY),kwargs.get('cutoff',DAY+timedelta(days=1)))

    def test_owned_membership_and_private_repr(self):
        product=inventory()
        product['content']['devices'].append({'device':{'id':'unassigned','deviceType':'zappi','serialNumber':'999'}})
        hubs=history.parse_products(product)
        self.assertEqual((hubs[0].id,hubs[0].serials),('synthetic-hub',('123',)))
        self.assertEqual(repr(hubs[0]),'HistoryHub()')

    def test_rejects_invalid_product_envelopes_and_duplicate_identity(self):
        for value in [None,{}, {'status':False}, {'status':True,'content':{'hubs':{},'devices':[]}}]:
            with self.subTest(value=value),self.assertRaises(PortalError):history.parse_products(value)
        for kind in ['device','hub','serial','binding','timezone']:
            product=inventory()
            if kind=='device':product['content']['devices']*=2
            elif kind=='hub':product['content']['hubs']*=2
            elif kind=='binding':product['content']['hubs'][0]['deviceIds']*=2
            elif kind=='timezone':product['content']['devices'][0]['device']['timeZoneRegion']='America/New_York'
            else:product['content']['devices'][0]['device']['serialNumber']='not-a-serial'
            with self.subTest(kind=kind),self.assertRaises(PortalError):history.parse_products(product)

    def test_non_zappi_and_deleted_devices_not_imported(self):
        for value in ['eddi','harvi','libbi']:
            product=inventory();product['content']['devices'][0]['device']['deviceType']=value
            self.assertEqual(history.parse_products(product),())
        product=inventory();product['content']['devices'][0]['device']['isDeleted']=True
        self.assertEqual(history.parse_products(product),())

    def test_six_phase_fields_joules_to_csv_precision(self):
        energy,missing=self.parse([row(**{key:600000 for key in history.ENERGY_FIELDS})])
        self.assertEqual(energy,{'123|2026-12-07T00:00:00+00:00':1.0})
        self.assertEqual(missing,23)
        self.assertEqual(next(iter(self.parse([row(h1b=4444444)])[0].values())),1.235)

    def test_present_zero_record_is_distinct_from_absent_or_nd(self):
        energy,missing=self.parse([row(0),row(1,nd=True,h1b=3600000),row(3,h1d=0)])
        self.assertEqual(list(energy.values()),[0,0])
        self.assertEqual(missing,22)

    def test_midnight_default_and_foreign_groups(self):
        value=row(h1b=3600000);value.pop('hr')
        energy,missing=history.parse_hourly({'U123':[value],'U999':[row(h1b=999999)]},('123',),DAY,DAY,DAY+timedelta(days=1))
        self.assertEqual(list(energy.values()),[1])
        self.assertEqual(missing,23)

    def test_unknown_device_prefix_not_guessed_or_double_bound(self):
        self.assertEqual(history.parse_hourly({'123':[row()]},('123',),DAY,DAY,DAY+timedelta(days=1)),({},24))
        with self.assertRaises(PortalError):history.parse_hourly({'U123':[row()],'Z123':[row()]},('123',),DAY,DAY,DAY+timedelta(days=1))

    def test_invalid_values_dates_and_conflicting_duplicates(self):
        cases=[row(h1d=-1),row(h1b=float('nan')),row(h2d=True),row(h3b=None),row(nd='false'),dict(yr=2026,mon=13,dom=1),dict(yr=True,mon=12,dom=7),dict(yr=2026,mon=12,dom=7,min=30)]
        for value in cases:
            with self.subTest(value=value),self.assertRaises(PortalError):self.parse([value])
        with self.assertRaises(PortalError):self.parse([row(h1b=1),row(h1b=3600000)])
        self.assertEqual(len(self.parse([row(),row()])[0]),1)

    def test_endpoint_boundary_overlap_and_completed_cutoff(self):
        rows=[row(22,h1b=3600000),row(23,h1b=3600000),dict(yr=2026,mon=12,dom=8,h1b=3600000)]
        energy,missing=self.parse(rows,start=DAY+timedelta(hours=22),cutoff=DAY+timedelta(hours=23))
        self.assertEqual(len(energy),1);self.assertEqual(missing,0)

    def test_uk_dst_days_use_utc_hours(self):
        for now,expected in [(datetime(2026,3,30,12,tzinfo=UTC),23),(datetime(2026,10,26,12,tzinfo=UTC),25)]:
            cutoff=history.completed_cutoff(now)
            start=history.completed_cutoff(now-timedelta(days=1))
            self.assertEqual((cutoff-start).total_seconds()/3600,expected)
            day=start.replace(hour=0)
            imported={};missing=0
            while day<cutoff:
                rows=[dict(yr=day.year,mon=day.month,dom=day.day,hr=h,h1b=3600000) for h in range(24)]
                a,b=history.parse_hourly({'U123':rows},('123',),day,start,cutoff)
                imported.update(a);missing+=b;day+=timedelta(days=1)
            self.assertEqual((len(imported),sum(imported.values()),missing),(expected,expected,0))

    def test_initial_and_outage_overlap_windows(self):
        now=datetime(2026,12,10,12,tzinfo=UTC)
        self.assertEqual(history.first_day(now),datetime(2026,9,10,23,tzinfo=UTC))
        self.assertEqual(history.first_day(now,now),datetime(2026,12,3,tzinfo=UTC))
        self.assertEqual(history.first_day(now,now-timedelta(days=20)),datetime(2026,11,13,tzinfo=UTC))

    def test_manual_history_retained_portal_refresh_and_local_precedence(self):
        ledger={'energy':{'manual':4,'portal':1},'portal_energy_keys':['portal']}
        history.merge_downloaded_energy(ledger,{'manual':100,'portal':2,'new':3},{'new':5})
        self.assertEqual(ledger['energy'],{'manual':4,'portal':2,'new':5})
        self.assertEqual(ledger['portal_energy_keys'],['portal'])
        before=dict(ledger['energy'])
        history.merge_downloaded_energy(ledger,{'manual':100,'portal':2,'new':3},{'new':5})
        self.assertEqual(ledger['energy'],before)

    def test_ambiguous_remote_session_reported_without_changing_strict_import(self):
        header='Zappi Serial,Plugged Date,Plugged Time,Unplugged Date,Unplugged Time,Charge Start Date,Charge Start Time,Charge Stop Date,Charge Stop Time,Charge Delivered (kWh),Green Energy Delivered (kWh)\n'
        text=header+'123,10/25/2026,01:00,10/25/2026,03:00,10/25/2026,01:00,10/25/2026,02:00,1,0\n'
        cutoff=datetime(2026,10,26,tzinfo=UTC)
        self.assertEqual(core.parse_sessions_csv_with_gaps(text,cutoff),({},1))
        with self.assertRaises(core.AmbiguousLocalTimeError):core.parse_sessions_csv(text,cutoff)

if __name__=='__main__':unittest.main()

class TestCsvCompatibility(unittest.TestCase):
    def test_observed_empty_session_export_is_valid_but_wrong_schema_is_not(self):
        for text in ('','\ufeff',' \r\n'):
            self.assertEqual(core.parse_sessions_csv_with_gaps(text,DAY),({},0))
        with self.assertRaises(ValueError):core.parse_sessions_csv_with_gaps('<html>sign in</html>',DAY)
        with self.assertRaises(ValueError):core.parse_sessions_csv('',DAY)

    def test_csv_utc_and_legacy_local_interpretation_are_explicit(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path=pathlib.Path(folder)/'usage.csv'
            path.write_text('Timestamp,My home-123 (kW)\n07/01/2026 01:00,1\n')
            cutoff=datetime(2026,7,2,tzinfo=UTC)
            self.assertIn('123|2026-07-01T01:00:00+00:00',core.read_usage(path,cutoff,timestamp_zone='UTC'))
            self.assertIn('123|2026-07-01T00:00:00+00:00',core.read_usage(path,cutoff))
            path.write_text('Timestamp,My home-123 (kW)\n10/25/2026 01:00,1\n')
            cutoff=datetime(2026,10,26,tzinfo=UTC)
            self.assertEqual(len(core.read_usage(path,cutoff,timestamp_zone='UTC')),1)
            with self.assertRaises(core.AmbiguousLocalTimeError):core.read_usage(path,cutoff)
            with self.assertRaises(ValueError):core.read_usage(path,cutoff,timestamp_zone='other')

class TestCounterAnchors(unittest.TestCase):
    def test_partial_backfill_carries_old_baseline_without_inventing_energy(self):
        existing={'123|2026-12-01T00:00:00+00:00':4}
        ledger={'energy':dict(existing)}
        history.remember_statistic_baselines(ledger,{})
        history.merge_downloaded_energy(ledger,{'123|2026-09-11T00:00:00+00:00':1},{})
        energy,_=core.statistics(ledger['energy'],{},ledger['statistic_baselines'])['123']
        values={row['start'].isoformat():row['sum'] for row in energy}
        self.assertEqual(values['2026-11-30T23:00:00+00:00'],1)
        self.assertEqual(values['2026-12-01T00:00:00+00:00'],5)
        self.assertNotIn('123|2026-11-30T23:00:00+00:00',ledger['energy'])
        self.assertEqual(len(ledger['energy']),2)
        # Upgrade recovery can identify the original manual anchor after a partial import.
        ledger.pop('statistic_baselines')
        history.remember_statistic_baselines(ledger,{})
        self.assertIn('2026-11-30T23:00:00+00:00',ledger['statistic_baselines']['123'])

class TestExplicitCorrections(unittest.TestCase):
    def test_all_requested_hours_validate_before_any_mutation(self):
        from copy import deepcopy
        key='123|'+DAY.isoformat();other='123|'+(DAY+timedelta(hours=1)).isoformat()
        ledger={'energy':{key:0,other:2}};before=deepcopy(ledger)
        with self.assertRaises(ValueError):history.correct_cached_zeros(ledger,{key:1,other:5},[DAY.isoformat(),(DAY+timedelta(hours=1)).isoformat()],DAY+timedelta(days=1))
        self.assertEqual(ledger,before)

    def test_ambiguous_charger_future_and_unaware_hours_are_rejected(self):
        key='123|'+DAY.isoformat();ledger={'energy':{key:0}}
        for hours in [[DAY.replace(tzinfo=None).isoformat()],[(DAY+timedelta(minutes=30)).isoformat()],[DAY.isoformat(),DAY.isoformat()]]:
            with self.assertRaises(ValueError):history.correct_cached_zeros(ledger,{key:1},hours,DAY+timedelta(days=1))
        with self.assertRaises(ValueError):history.correct_cached_zeros(ledger,{key:1,'456|'+DAY.isoformat():2},[DAY.isoformat()],DAY+timedelta(days=1))
        with self.assertRaises(ValueError):history.correct_cached_zeros(ledger,{key:1},[DAY.isoformat()],DAY)

    def test_new_nonzero_csv_value_supersedes_explicit_override(self):
        key='123|'+DAY.isoformat();ledger={'energy':{key:0}}
        history.correct_cached_zeros(ledger,{key:3},[DAY.isoformat()],DAY+timedelta(days=1))
        history.merge_downloaded_energy(ledger,{key:99},{key:0});history.apply_saved_corrections(ledger,{key:0})
        self.assertEqual(ledger['energy'][key],3)
        history.merge_downloaded_energy(ledger,{key:99},{key:4});history.apply_saved_corrections(ledger,{key:4})
        self.assertEqual(ledger['energy'][key],4)
        self.assertEqual(ledger['manual_energy_corrections'],{})
