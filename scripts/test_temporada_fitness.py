"""Verificacao aritmetica independente dos cenarios, sem modificar dados."""
import json
import unittest
from datetime import date
from pathlib import Path
from analisar_temporada_fitness import allocate, round5


class SeasonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((Path(__file__).resolve().parents[1]/
            'output/fitness_temporada_dez2026_abr2027/analise.json').read_text(encoding='utf8'))

    def test_allocation(self):
        self.assertEqual(sum(allocate(105, {'a':.5, 'b':.3, 'c':.2}, 5).values()), 105)
        self.assertEqual(allocate(10, {'a':1, 'b':1}, 5), {'a':5, 'b':5})
        self.assertEqual(round5(12.5),15)

    def test_reference_and_conversions(self):
        records = self.data['cohort_training_records']
        for p in self.data['proposals']:
            c = p['cohort']
            if c['grouping'] == 'tipo_e_idade':
                group = [r for r in records if r['type'] == c['type'] and r['young'] == c['observed_age_under91']]
            elif c['grouping'] == 'tipo':
                group = [r for r in records if r['type'] == c['type']]
            elif c['grouping'] == 'idade':
                group = [r for r in records if r['young'] == c['observed_age_under91']]
            else:
                group = records
            self.assertEqual(c['n'],len(group))
            conversion = sum(r['actual'] for r in group)/sum(r['rate'] for r in group)
            rate = (p['reference91']['rate']+p['reference28']['rate'])/2
            self.assertAlmostEqual(conversion,c['equivalent_days'])
            self.assertEqual(round5(rate*conversion),p['base'])
            self.assertEqual(sum(p['colors'].values()),p['base'])
            self.assertEqual(sum(p['months'].values()),p['base'])

    def test_backtest_metrics(self):
        b = self.data['backtest']
        rows = b['rows']
        denominator = sum(r['actual'] for r in rows)
        for label,key in [('seasonal','forecast'),('no_seasonality','naive_no_seasonality'),('cohort','cohort_forecast')]:
            self.assertAlmostEqual(b[label]['wape'],sum(abs(r[key]-r['actual']) for r in rows)/denominator)
            self.assertAlmostEqual(b[label]['aggregate_bias'],sum(r[key]-r['actual'] for r in rows)/denominator)
        self.assertEqual(denominator+b['future_or_inactive_design_units'],b['observed_all_designs'])

    def test_period_and_totals(self):
        days = (date.fromisoformat(self.data['end'])-date.fromisoformat(self.data['start'])).days+1
        self.assertEqual(days,151)
        self.assertEqual(self.data['horizon_days'],days)
        self.assertEqual(sum(self.data['month_totals'].values()),2810)
        for key in ['low','base','high']:
            self.assertEqual(sum(p[key] for p in self.data['proposals']),self.data['totals'][key])


if __name__ == '__main__':
    unittest.main()
