import unittest, importlib.util, pathlib, tempfile
from datetime import datetime, timezone
spec = importlib.util.spec_from_file_location('core', pathlib.Path(__file__).parents[1]/'custom_components/myenergi_history/core.py')
core = importlib.util.module_from_spec(spec); spec.loader.exec_module(core)
class TestCore(unittest.TestCase):
    def test_cutoff_and_cost(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'usage.csv'; p.write_text('Timestamp,My home-123 (kW),Home (kW)\n12/07/2026 23:00,4,1\n12/08/2026 00:00,8,1\n')
            ledger=core.read_usage(p,datetime(2026,12,8,tzinfo=timezone.utc))
            self.assertEqual(len(ledger),1)
            self.assertIsNone(core.statistics(ledger,{})['123'][1])
            rates={'2026-12-07T23:00:00+00:00':.1,'2026-12-07T23:30:00+00:00':.2}
            e,c=core.statistics(ledger,rates)['123']; self.assertEqual(e[-1]['sum'],4); self.assertAlmostEqual(c[-1]['sum'],.6)
    def test_dst(self):
        with self.assertRaises(ValueError): core.local_timestamp('10/25/2026 01:00')
    def test_reimport(self):
        ledger={'123|2026-12-07T23:00:00+00:00':4}; ledger.update(ledger.copy()); self.assertEqual(core.statistics(ledger,{})['123'][0][-1]['sum'],4)
if __name__=='__main__': unittest.main()
