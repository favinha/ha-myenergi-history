"""Grid source selection, delayed corrections and cumulative continuity."""
import copy
import importlib
from pathlib import Path
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PACKAGE = 'grid_unit_package'
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).parents[1] / 'custom_components/myenergi_history')]
sys.modules.setdefault(PACKAGE, package)
grid = importlib.import_module(PACKAGE + '.grid_core')
START = datetime(2026, 12, 12, tzinfo=timezone.utc)


def counter(values):
    total = 100.0
    rows = [{'start': (START-timedelta(hours=1)).timestamp(), 'sum': total}]
    for i, value in enumerate(values):
        total += value
        rows.append({'start': (START+timedelta(hours=i)).timestamp(), 'sum': total})
    return rows


class GridCore(unittest.TestCase):
    def test_historical_recorder_changes_preserve_first_hour_and_sparse_source_boundary(self):
        # Recorder's Energy API starts a new statistic from zero and uses the
        # last recorded sum across a sparse external-history boundary.
        end = START+timedelta(hours=4)
        energy = [{'start': START.timestamp(), 'sum': 4.942, 'change': 4.942},
                  {'start': (START+timedelta(hours=3)).timestamp(), 'sum': 9.409, 'change': 4.467}]
        cost = [{'start': START.timestamp(), 'sum': .3267, 'change': .3267},
                {'start': (START+timedelta(hours=3)).timestamp(), 'sum': .62172, 'change': .29502}]
        hours = grid.merge_hours({}, {'historical_energy': energy, 'historical_cost': cost}, START, end)
        self.assertEqual(len(hours), 2)
        self.assertAlmostEqual(grid.statistics(hours, START)[0][-1]['sum'], 9.409)
        self.assertAlmostEqual(grid.statistics(hours, START)[1][-1]['sum'], .62172)
        # Live meter counters still need adjacent hours even if Recorder
        # supplies a change spanning a gap.
        live = grid.merge_hours({}, {'live_energy': energy, 'live_cost': cost}, START, end)
        self.assertFalse(live)

    def test_uk_clock_change_keeps_each_of_25_utc_hours_once(self):
        uk = ZoneInfo('Europe/London')
        start = datetime(2026, 10, 25, tzinfo=uk).astimezone(timezone.utc)
        end = datetime(2026, 10, 26, tzinfo=uk).astimezone(timezone.utc)
        self.assertEqual((end-start).total_seconds(), 25*3600)
        rows = [{'start': (start+timedelta(hours=i-1)).timestamp(), 'sum': i} for i in range(26)]
        hours = grid.merge_hours({}, {'live_energy': rows, 'live_cost': rows}, start, end)
        self.assertEqual(len(hours), 25)
        self.assertEqual(grid.statistics(hours, start)[0][-1]['sum'], 25)

    def test_today_uses_live_once_and_history_replaces_both_energy_and_cost(self):
        sources = {'historical_energy': counter([4, 5]), 'historical_cost': counter([.26, .33]),
                   'live_energy': counter([4.01, 4.99, 6]), 'live_cost': counter([1.4, 1.8, 2.1])}
        original = copy.deepcopy(sources)
        hours = grid.merge_hours({}, sources, START, START+timedelta(hours=3))
        energy, cost = grid.statistics(hours, START)
        self.assertAlmostEqual(energy[-1]['sum'], 15)
        self.assertAlmostEqual(cost[-1]['sum'], 2.69)
        self.assertEqual([x['source'] for x in hours.values()], ['historical', 'historical', 'live'])
        sources['historical_energy'] = counter([4, 5, 6.02])
        sources['historical_cost'] = counter([.26, .33, .39732])
        recovered = grid.merge_hours(hours, sources, START, START+timedelta(hours=3))
        self.assertEqual(hours, grid.merge_hours(hours, {}, START, START+timedelta(hours=3)))
        self.assertAlmostEqual(grid.statistics(recovered, START)[0][-1]['sum'], 15.02)
        self.assertAlmostEqual(grid.statistics(recovered, START)[1][-1]['sum'], .98732)
        self.assertEqual(original['live_energy'], sources['live_energy'])
        self.assertEqual(hours[next(reversed(hours))]['source'], 'live')

    def test_history_energy_without_matching_cost_keeps_the_live_pair(self):
        hours = grid.merge_hours({}, {'historical_energy': counter([9]), 'live_energy': counter([8]),
                                    'live_cost': counter([2])}, START, START+timedelta(hours=1))
        self.assertEqual(next(iter(hours.values())), {'energy': 8, 'cost': 2, 'source': 'live'})

    def test_never_allocates_gap_or_reset_counter_to_a_single_hour(self):
        for rows in (counter([1, 2, 3])[::2], counter([-1]),
                     [{'start': START.timestamp(), 'sum': float('nan')}],
                     [{'start': START.timestamp()+1, 'sum': 3}]):
            self.assertFalse(grid.increments(rows, nonnegative=True))
        self.assertFalse(grid.increments(counter([float('inf')]), nonnegative=True))
        self.assertFalse(grid.increments([{'start': START.timestamp(), 'sum': True}], nonnegative=True))

    def test_retains_accepted_history_when_upstream_missing_or_live_differs(self):
        accepted = grid.merge_hours({}, {'historical_energy': counter([5]), 'historical_cost': counter([.33])},
                                    START, START+timedelta(hours=1))
        changed = grid.merge_hours(accepted, {'live_energy': counter([9]), 'live_cost': counter([3])},
                                   START, START+timedelta(hours=1))
        self.assertEqual(accepted, changed)

    def test_no_invented_zero_for_missing_hour_and_previous_day_anchor(self):
        sources = {'live_energy': counter([1, 2, 3]), 'live_cost': counter([.1, .2, .3])}
        sources['live_energy'].pop(2)
        hours = grid.merge_hours({}, sources, START, START+timedelta(hours=3))
        self.assertEqual(len(hours), 1)
        energy, _ = grid.statistics(hours, START)
        self.assertEqual(energy[0], {'start': START-timedelta(hours=1), 'sum': 0, 'state': 0})
        self.assertEqual(energy[-1]['sum']-energy[0]['sum'], 1)

    def test_negative_tariff_cost_is_valid_and_current_hour_is_excluded(self):
        sources = {'historical_energy': counter([1, 2]), 'historical_cost': counter([-.05, .2])}
        hours = grid.merge_hours({}, sources, START, START+timedelta(hours=1))
        self.assertAlmostEqual(grid.statistics(hours, START)[1][-1]['sum'], -.05)
        self.assertEqual(len(hours), 1)

    def test_finite_inputs_cannot_publish_overflowed_differences_or_totals(self):
        rows = [{'start': (START-timedelta(hours=1)).timestamp(), 'sum': -1e308},
                {'start': START.timestamp(), 'sum': 1e308}]
        self.assertFalse(grid.increments(rows, nonnegative=True))
        hours = {(START+timedelta(hours=i)).isoformat(): {'energy': 1e308, 'cost': 1, 'source': 'live'}
                 for i in range(2)}
        with self.assertRaisesRegex(ValueError, 'finite'):
            grid.statistics(hours, START)

    def test_correction_recomputes_following_cumulative_rows_without_mutating_inputs(self):
        sources = {'live_energy': counter([1, 2, 3]), 'live_cost': counter([.2, .4, .6])}
        saved = grid.merge_hours({}, sources, START, START+timedelta(hours=3))
        before = copy.deepcopy(saved)
        sources.update(historical_energy=counter([1.1]), historical_cost=counter([.1]))
        corrected = grid.merge_hours(saved, sources, START, START+timedelta(hours=3))
        self.assertEqual(saved, before)
        self.assertAlmostEqual(grid.statistics(corrected, START)[0][-1]['sum'], 6.1)
        self.assertAlmostEqual(grid.statistics(corrected, START)[1][-1]['sum'], 1.1)
