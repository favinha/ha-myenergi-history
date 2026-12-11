import csv, importlib.util, io, unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

spec = importlib.util.spec_from_file_location('octopus_csv', Path(__file__).parents[1] / 'custom_components/myenergi_history/octopus_csv.py')
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
UTC = timezone.utc
START = datetime(2026, 12, 8, 13, tzinfo=UTC)
CUTOFF = datetime(2026, 12, 10, tzinfo=UTC)


def csv_data(rows=None):
    out = io.StringIO(); writer = csv.writer(out); writer.writerow(module.HEADERS)
    writer.writerows(rows or [[1, 6.6, 6.6, 2, 13.2, 6.6, START.isoformat(), (START + timedelta(minutes=30)).isoformat()],
                             [1, 36.3918, 36.3918, 0, 0, 6.6, (START + timedelta(minutes=30)).isoformat(), (START + timedelta(hours=1)).isoformat()]])
    return out.getvalue().encode()


class SupplierCsv(unittest.TestCase):
    def test_pence_conversion_zero_defaults_and_source_costs(self):
        records, digest = module.parse_export(csv_data(), CUTOFF)
        self.assertEqual(records[START.isoformat()]['gbp_per_kwh'], .066)
        self.assertIsNone(records[(START + timedelta(minutes=30)).isoformat()]['gbp_per_kwh'])
        ledger, changed = module.merge_export({'energy': {'123|' + START.isoformat(): 4}}, '123', records, digest, CUTOFF)
        self.assertEqual(changed, 2)
        self.assertEqual(module.charger_rates(ledger, True), {'123|' + START.isoformat(): .066})
        self.assertEqual(module.supplier_statistics(ledger)['123'][-1]['sum'], .132)
        self.assertEqual(module.merge_export(ledger, '123', records, digest, CUTOFF + timedelta(days=1)), (ledger, 0))
        ledger['manual_rates'] = {START.isoformat(): .2}
        self.assertFalse(module.charger_rates(ledger, True))
        self.assertFalse(module.charger_rates(ledger, False))

    def test_peak_ev_price_is_retained_not_assumed_discounted(self):
        rows = [[0, 0, 36.3918, 1, 36.3918, 36.3918, (START + i * timedelta(minutes=30)).isoformat(), (START + (i + 1) * timedelta(minutes=30)).isoformat()] for i in range(2)]
        records, _ = module.parse_export(csv_data(rows), CUTOFF)
        self.assertEqual(records[START.isoformat()]['gbp_per_kwh'], .363918)

    def test_dst_repeated_wall_clock_hours_are_distinct_utc_intervals(self):
        stamps = ['2026-10-25T01:00:00+01:00', '2026-10-25T01:30:00+01:00', '2026-10-25T01:00:00+00:00', '2026-10-25T01:30:00+00:00', '2026-10-25T02:00:00+00:00']
        rows = [[0, 0, 6.6, 1, 6.6, 6.6, a, b] for a, b in zip(stamps, stamps[1:])]
        records, _ = module.parse_export(csv_data(rows), CUTOFF)
        self.assertEqual(len(records), 4)
        self.assertEqual(min(records), '2026-10-25T00:00:00+00:00')
        self.assertEqual(max(records), '2026-10-25T01:30:00+00:00')

    def test_malformed_prices_dates_arithmetic_and_future_rows_rejected(self):
        base = list(csv.reader(io.StringIO(csv_data().decode())))[1:]
        mutations = [(3, '-1'), (4, '99'), (5, 'NaN'), (5, 'Infinity'), (3, 'True'), (6, '2026-12-08T13:00:00')]
        for column, value in mutations:
            rows = [list(row) for row in base]; rows[0][column] = value
            with self.subTest(column=column, value=value), self.assertRaises(ValueError):
                module.parse_export(csv_data(rows), CUTOFF)
        with self.assertRaises(ValueError): module.parse_export(csv_data(), START.replace(hour=0))
        with self.assertRaises(ValueError): module.parse_export(csv_data().replace(b'Home Consumption', b'Unknown Consumption'), CUTOFF)

    def test_conflicts_and_missing_intervals_never_double_or_fill_costs(self):
        rows = list(csv.reader(io.StringIO(csv_data().decode())))[1:]
        identical = rows + [rows[0]]
        records, _ = module.parse_export(csv_data(identical), CUTOFF)
        self.assertEqual(len(records), 2)
        bad = [*rows, [*rows[0]]]; bad[-1][3:6] = ['1', '6.6', '6.6']
        with self.assertRaises(ValueError): module.parse_export(csv_data(bad), CUTOFF)
        gap = [list(row) for row in rows]
        gap[1][-2:] = [(START + timedelta(hours=1)).isoformat(), (START + timedelta(hours=1, minutes=30)).isoformat()]
        with self.assertRaises(ValueError): module.parse_export(csv_data(gap), CUTOFF)
        ledger = {'octopus_ev_records': {'123|' + START.isoformat(): {'cost_gbp': .1}, '123|' + (START + timedelta(hours=2, minutes=30)).isoformat(): {'cost_gbp': .1}}}
        self.assertIsNone(module.supplier_statistics(ledger)['123'])

    def test_supplier_rounding_tolerance_is_small_and_explicit(self):
        rows = [[0, 0, 36.3918, '3.32034', '120.83299', '36.3918', (START + i * timedelta(minutes=30)).isoformat(), (START + (i + 1) * timedelta(minutes=30)).isoformat()] for i in range(2)]
        module.parse_export(csv_data(rows), CUTOFF)
        rows[0][4] = '120.834'
        with self.assertRaises(ValueError): module.parse_export(csv_data(rows), CUTOFF)
