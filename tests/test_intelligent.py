import importlib.util
from pathlib import Path
from datetime import datetime, timedelta, timezone
import unittest

spec = importlib.util.spec_from_file_location('intelligent', Path(__file__).parents[1] / 'custom_components/myenergi_history/intelligent.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
UTC = timezone.utc
START = datetime(2026, 12, 8, 13, tzinfo=UTC)
CUTOFF = datetime(2026, 12, 10, tzinfo=UTC)
KEY = START.isoformat()
BINDING = ('synthetic-point', 'synthetic-meter')
ENERGY = {'123|' + KEY: 4}


def snapshot(kind='current_day_rates', occurred=None, written=None, **change):
    row = {'start': START.isoformat(), 'end': (START + timedelta(minutes=30)).isoformat(),
           'value_inc_vat': .066, 'is_intelligent_adjusted': True, **change}
    attrs = {'mpan': BINDING[0], 'serial_number': BINDING[1], 'is_export': False,
             'event_type': module.PREFIX + kind, 'rates': [row]}
    return kind, occurred or START + timedelta(hours=1), written or START + timedelta(hours=1), attrs


class ObservedDiscounts(unittest.TestCase):
    def read(self, snapshots, cutoff=CUTOFF):
        return module.observed_discounts(snapshots, BINDING, ENERGY, cutoff, CUTOFF)

    def test_post_interval_prices_are_gbp_and_idempotent(self):
        prices, report = self.read([snapshot(), snapshot()])
        self.assertEqual(prices[KEY]['gbp_per_kwh'], .066)
        self.assertEqual(report['conflicting_slots'], 0)
        ledger = {'rates': {KEY: .36}, 'energy': ENERGY}
        planned, _ = module.recovery_plan(ledger, prices)
        ledger['intelligent_rate_evidence'] = planned
        self.assertEqual(module.recovery_plan(ledger, prices), ({}, 0))
        self.assertEqual(ledger['rates'][KEY], .36)

    def test_forecast_restore_and_next_day_cannot_prove_discount(self):
        for item in [snapshot(occurred=START - timedelta(hours=1)),
                     snapshot(written=START), snapshot(kind='next_day_rates')]:
            with self.subTest(item=item):
                prices, _ = self.read([item])
                self.assertFalse(prices)

    def test_current_day_and_future_event_are_excluded(self):
        self.assertFalse(self.read([snapshot()], cutoff=START.replace(hour=0))[0])
        self.assertFalse(self.read([snapshot(occurred=CUTOFF + timedelta(days=1), written=CUTOFF + timedelta(days=1))])[0])

    def test_capped_bool_malformed_and_nonfinite_are_excluded(self):
        for change in [{'is_capped': True}, {'value_inc_vat': True}, {'value_inc_vat': float('nan')},
                       {'value_inc_vat': float('inf')}, {'start': '2026-12-08T13:00:00'},
                       {'end': (START + timedelta(minutes=15)).isoformat()}, {'is_intelligent_adjusted': False}]:
            with self.subTest(change=change):
                self.assertFalse(self.read([snapshot(**change)])[0])

    def test_binding_export_and_event_kind_must_match(self):
        for field, value in [('mpan', 'wrong'), ('serial_number', 'wrong'), ('is_export', True), ('event_type', 'untrusted')]:
            item = snapshot(); item[3][field] = value
            self.assertFalse(self.read([item])[0])
        item = snapshot(); item[3].pop('is_export')  # Upstream 19.3.0 event payload omits this flag.
        self.assertEqual(self.read([item])[0][KEY]['gbp_per_kwh'], .066)

    def test_conflicting_observed_prices_are_withheld(self):
        prices, report = self.read([snapshot(), snapshot(value_inc_vat=.07)])
        self.assertFalse(prices)
        self.assertEqual(report['conflicting_slots'], 1)

    def test_manual_and_existing_evidence_cannot_be_overwritten(self):
        prices, _ = self.read([snapshot()])
        self.assertFalse(module.recovery_plan({'manual_rates': {KEY: .25}}, prices)[0])
        self.assertFalse(module.recovery_plan({'rates': {KEY: .05}}, prices)[0])
        saved = {KEY: {**prices[KEY], 'gbp_per_kwh': .07}}
        self.assertEqual(module.recovery_plan({'intelligent_rate_evidence': saved}, prices), ({}, 1))
        ledger = {'rates': {KEY: .36}, 'adjusted_rates': {KEY: .08}, 'intelligent_rate_evidence': prices,
                  'manual_rates': {KEY: .20}}
        self.assertEqual(module.effective_rates(ledger, True)[KEY], .20)
        ledger.pop('manual_rates')
        self.assertEqual(module.effective_rates(ledger, True)[KEY], .066)
        self.assertEqual(module.effective_rates(ledger, False)[KEY], .36)
