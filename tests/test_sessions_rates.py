import unittest, importlib.util, pathlib, tempfile
from datetime import datetime, timezone, timedelta
spec=importlib.util.spec_from_file_location('core',pathlib.Path(__file__).parents[1]/'custom_components/myenergi_history/core.py')
core=importlib.util.module_from_spec(spec); spec.loader.exec_module(core)
UTC=timezone.utc
CUTOFF=datetime(2026,12,8,tzinfo=UTC)
HEADER='Zappi Serial,Plugged Date,Plugged Time,Unplugged Date,Unplugged Time,Charge Start Date,Charge Start Time,Charge Stop Date,Charge Stop Time,Charge Delivered (kWh),Green Energy Delivered (kWh)\n'
ROW='123,12/7/2026,21:00,12/7/2026,23:59,12/7/2026,22:30,12/7/2026,23:30,4,1\n'
class TestSessions(unittest.TestCase):
    def parse(self,rows):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'sessions.csv';p.write_text(HEADER+rows)
            return core.read_sessions(p,CUTOFF)
    def test_idempotent_multicharger(self):
        a=self.parse(ROW+ROW+ROW.replace('123,','456,'))
        self.assertEqual(len(a),2)
        a.update(self.parse(ROW.replace(',4,1',',5,1')))
        self.assertEqual(sum(x['delivered_kwh'] for x in a.values()),9)
    def test_conflicting_duplicate(self):
        with self.assertRaises(ValueError): self.parse(ROW+ROW.replace(',4,1',',5,1'))
    def test_reconcile_partial_hours(self):
        a=self.parse(ROW); ledger={'123|2026-12-07T22:00:00+00:00':2,'123|2026-12-07T23:00:00+00:00':6}
        r=next(iter(core.reconcile(ledger,a,CUTOFF).values())); self.assertEqual(r['difference_kwh'],0)
        ledger.popitem();r=next(iter(core.reconcile(ledger,a,CUTOFF).values()));self.assertIsNone(r['usage_kwh']);self.assertEqual(r['missing_hours'],1)
    def test_incomplete_session(self):
        self.assertEqual(self.parse(ROW.replace('12/7/2026,23:59','12/8/2026,01:00')),{})
    def test_bad_green_energy(self):
        with self.assertRaises(ValueError):self.parse(ROW.replace(',4,1',',4,5'))
    def test_windows(self):
        self.assertEqual((core.sync_window(CUTOFF)[1]-core.sync_window(CUTOFF)[0]).days,90)
        self.assertEqual((core.sync_window(CUTOFF,CUTOFF)[1]-core.sync_window(CUTOFF,CUTOFF)[0]).days,7)
        self.assertEqual((core.sync_window(CUTOFF,CUTOFF-timedelta(days=10))[1]-core.sync_window(CUTOFF,CUTOFF-timedelta(days=10))[0]).days,17)
class TestRates(unittest.TestCase):
    def item(self,**kw):
        return dict(start='2026-12-07T23:00:00Z',end='2026-12-07T23:30:00Z',value_inc_vat=.07,**kw)
    def test_adjusted_opt_in(self):
        row=self.item(is_intelligent_adjusted=True)
        self.assertEqual(core.event_rates([row],CUTOFF),{})
        self.assertEqual(core.event_rates([row],CUTOFF,True),{'2026-12-07T23:00:00+00:00':.07})
    def test_capped_and_future(self):
        self.assertEqual(core.event_rates([self.item(is_capped=True)],CUTOFF,True),{})
        self.assertEqual(core.event_rates([self.item()],CUTOFF-timedelta(hours=1)),{})
    def test_negative_rate(self):
        row=self.item();row['value_inc_vat']=-.01
        self.assertEqual(list(core.event_rates([row],CUTOFF).values()),[-.01])
    def test_invalid_interval(self):
        row=self.item();row['end']='2026-12-07T23:31:00Z'
        with self.assertRaises(ValueError):core.event_rates([row],CUTOFF)
    def test_snapshot_replaces_provenance(self):
        base, adjusted = {}, {}
        key = '2026-12-07T23:00:00+00:00'
        core.merge_rate_snapshot(base, adjusted, [self.item()], CUTOFF)
        core.merge_rate_snapshot(base, adjusted, [self.item(is_intelligent_adjusted=True)], CUTOFF)
        self.assertEqual(base, {})
        self.assertEqual(adjusted, {key: .07})
        core.merge_rate_snapshot(base, adjusted, [self.item()], CUTOFF, fill_only=True)
        self.assertEqual(adjusted, {key: .07})
        core.merge_rate_snapshot(base, adjusted, [self.item()], CUTOFF)
        self.assertEqual(base, {key: .07})
        self.assertEqual(adjusted, {})
    def test_snapshot_conflict_is_atomic(self):
        base, adjusted = {}, {}
        with self.assertRaises(ValueError):
            core.merge_rate_snapshot(base, adjusted, [self.item(), self.item(is_intelligent_adjusted=True)], CUTOFF)
        self.assertEqual((base, adjusted), ({}, {}))
    def test_missing_slots_count_unique_charging_intervals(self):
        ledger = {'123|2026-12-07T23:00:00+00:00': 2,
                  '456|2026-12-07T23:00:00+00:00': 3,
                  '123|2026-12-07T22:00:00+00:00': 0}
        self.assertEqual(core.missing_rate_slots(ledger, {}), 2)
        self.assertEqual(core.missing_rate_slots(ledger, {'2026-12-07T23:00:00+00:00': .066}), 1)
if __name__=='__main__':unittest.main()
