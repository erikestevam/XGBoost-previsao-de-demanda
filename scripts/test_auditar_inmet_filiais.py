"""Testes locais determinísticos da auditoria meteorológica."""
import unittest
from datetime import datetime
from unittest.mock import patch
from pathlib import Path
from auditar_inmet_filiais import FILIAIS, number, distance, geometry_reference, audit_versions
from resolver_pontos_filiais_maps import point_from_url


class AuditTests(unittest.TestCase):
    def test_confirmed_mapping(self):
        m={f[0]:f for f in FILIAIS}
        self.assertEqual(m[5][1:4],('São José do Rio Preto','SP','3549805'))
        self.assertEqual(m[6][1:4],('Sombrio','SC','4217709'))

    def test_missing_does_not_become_zero(self):
        self.assertIsNone(number('-9999'))
        self.assertIsNone(number(''))
        self.assertIsNone(number('NaN'))
        self.assertEqual(number('0'),0)
        self.assertEqual(number(',5'),.5)

    def test_distance(self):
        self.assertEqual(distance(0,0,0,0),0)
        self.assertAlmostEqual(distance(0,0,0,1),111.195,places=2)

    def test_maps_uses_point_not_camera(self):
        p=point_from_url('https://www.google.com/maps/@-20,-40,18z/data=!8m2!3d-21.5!4d-41.2')
        self.assertEqual((p['latitude'],p['longitude']),(-21.5,-41.2))

    def test_camera_only_not_accepted(self):
        self.assertIsNone(point_from_url('https://www.google.com/maps/@-20,-40,18z'))

    def test_explicit_query_point(self):
        p=point_from_url('https://maps.google.com/?q=-20.5%2C-41.2')
        self.assertEqual((p['latitude'],p['longitude']),(-20.5,-41.2))

    def test_geometry(self):
        g={'features':[{'geometry':{'type':'Polygon','coordinates':[
            [[0,0],[2,0],[2,2],[0,2],[0,0]]]}}]}
        self.assertEqual(geometry_reference(g),(1,1))

    def test_version_conflicts_are_reported(self):
        p=Path(__file__).resolve()
        base={'code':'TEST','year':2026,'start':'2026-01-01','end':'2026-01-01',
              'source':'test','path':p}
        first=datetime(2026,1,1)
        with patch('auditar_inmet_filiais.observations',side_effect=[
                ({first:(20,0,50,1)},0,0),({first:(21,0,50,1)},0,0)]):
            d=audit_versions([dict(base),dict(base)])
        self.assertTrue(d['overlap_conflict'])
        self.assertEqual(d['expected_hours'],24)
        self.assertEqual(d['temperatura']['missing_hours'],23)
        self.assertEqual(d['temperatura']['longest_missing_run_hours'],23)


if __name__=='__main__':unittest.main()
