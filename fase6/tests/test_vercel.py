import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import server
from scripts import build_dataset
from scripts.celestrak import TransferGate
from scripts.vercel_build import copy_web_assets


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return json.dumps(self.payload).encode('utf-8')


class VercelAssetBuildTests(unittest.TestCase):
    def test_build_copies_page_and_nested_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            web_dir = root / 'web'
            asset_dir = web_dir / 'assets'
            asset_dir.mkdir(parents=True)
            (web_dir / 'index.html').write_text('<html>GeoPass</html>', encoding='utf-8')
            (asset_dir / 'app.css').write_text('body { color: #fff; }', encoding='utf-8')
            (asset_dir / 'app.js').write_text('void 0;', encoding='utf-8')
            public_dir = root / 'public'

            copy_web_assets(web_dir, public_dir)

            self.assertEqual((public_dir / 'index.html').read_text(encoding='utf-8'), '<html>GeoPass</html>')
            self.assertEqual((public_dir / 'assets' / 'app.css').read_text(encoding='utf-8'), 'body { color: #fff; }')
            self.assertEqual((public_dir / 'assets' / 'app.js').read_text(encoding='utf-8'), 'void 0;')


class VercelFilesystemTests(unittest.TestCase):
    def test_omm_fetch_returns_fresh_data_if_runtime_cannot_write_cache(self):
        csv_body = (
            'OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,'
            'RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,'
            'CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,'
            'BSTAR,MEAN_MOTION_DOT,MEAN_MOTION_DDOT\n'
            'ISS (ZARYA),1998-067A,2026-12-10T00:00:00,15.5,0.001,51.6,'
            '10,20,30,0,U,25544,999,1,0.0001,0.0001,0\n'
        ).encode('utf-8')

        class CsvResponse(FakeResponse):
            headers = {}
            status = 200
            def __init__(self, payload):
                super().__init__(payload)
                self._rest = csv_body
            def read(self, amt=-1):
                if amt is None or amt < 0:
                    body, self._rest = self._rest, b''
                    return body
                body, self._rest = self._rest[:amt], self._rest[amt:]
                return body

        config = {'celestrak_group': 'STATIONS', 'cache_hours': 12}
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(build_dataset, 'CACHE_PATH', Path(tmp) / 'source_omm.json'), \
             patch.object(build_dataset.tempfile, 'NamedTemporaryFile', side_effect=PermissionError('read-only')):
            returned, source = build_dataset.fetch_omm(config, refresh=True, gate=TransferGate(), opener=lambda request, timeout=None: CsvResponse(None))
        self.assertEqual(returned[0]['NORAD_CAT_ID'], 25544)
        self.assertEqual(returned[0]['OBJECT_NAME'], 'ISS (ZARYA)')
        self.assertIn('GROUP=STATIONS', source)
        self.assertIn('FORMAT=CSV', source)

    def test_geocode_returns_results_if_runtime_cannot_write_cache(self):
        rows = [{
            'lat': '-22.9056', 'lon': '-47.0596',
            'display_name': 'Campinas, São Paulo, Brasil',
            'address': {'country_code': 'br', 'ISO3166-2-lvl4': 'BR-SP'},
        }]
        with patch.object(server, '_load_geocode_cache', return_value={}), \
             patch.object(server, 'urlopen', return_value=FakeResponse(rows)), \
             patch('pathlib.Path.write_text', side_effect=PermissionError('read-only')):
            results = server.search_city('Campinas, SP')
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['name'], 'Campinas, São Paulo, Brasil')
        self.assertEqual(results[0]['timezone'], 'America/Sao_Paulo')


if __name__ == '__main__':
    unittest.main()
