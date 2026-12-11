import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class GeoPassApiTests(unittest.TestCase):
    def setUp(self):
        server._pass_cache.clear()
        server._dataset_cache = None
        self.client = server.app.test_client()

    def test_rejects_invalid_coordinates(self):
        response = self.client.post('/api/passes', json={
            'latitude': 91, 'longitude': -47, 'timezone': 'America/Sao_Paulo',
            'satellite_ids': ['25544']
        })
        self.assertEqual(response.status_code, 400)

    def test_requires_a_satellite_selection(self):
        response = self.client.post('/api/passes', json={
            'latitude': -22.9, 'longitude': -47.0, 'timezone': 'America/Sao_Paulo',
            'satellite_ids': []
        })
        self.assertEqual(response.status_code, 400)

    def test_rejects_more_than_twelve_satellites(self):
        ids = [str(value) for value in range(100, 113)]
        response = self.client.post('/api/passes', json={
            'latitude': -22.9, 'longitude': -47.0, 'timezone': 'America/Sao_Paulo',
            'satellite_ids': ids
        })
        self.assertEqual(response.status_code, 400)

    def test_rejects_unknown_timezone(self):
        response = self.client.post('/api/passes', json={
            'latitude': -22.9, 'longitude': -47.0, 'timezone': 'Not/A_Timezone',
            'satellite_ids': ['25544']
        })
        self.assertEqual(response.status_code, 400)

    def test_city_search_requires_manual_query(self):
        response = self.client.post('/api/geocode', json={'query': 'x'})
        self.assertEqual(response.status_code, 400)

    def test_brazil_timezone_suggestions(self):
        sao_paulo_row = {'address': {'country_code':'br', 'ISO3166-2-lvl4':'BR-SP'}}
        acre_row = {'address': {'country_code':'br', 'ISO3166-2-lvl4':'BR-AC'}}
        foreign_row = {'address': {'country_code':'us', 'ISO3166-2-lvl4':'US-CA'}}
        self.assertEqual(server.suggest_brazil_timezone(sao_paulo_row, -23.55, -46.63), 'America/Sao_Paulo')
        self.assertEqual(server.suggest_brazil_timezone(acre_row, -9.97, -67.81), 'America/Rio_Branco')
        self.assertIsNone(server.suggest_brazil_timezone(foreign_row, 34.05, -118.24))

    def test_dynamic_passes_use_the_selected_coordinates(self):
        fake_satellite = SimpleNamespace(name='ISS (ZARYA)', model=SimpleNamespace(satnum=25544))
        config = {'interval_hours': 24, 'pass_min_elevation_deg': 10.0}
        sample_pass = {
            'location_id': 'custom', 'satellite_id': '25544',
            'satellite_name': 'ISS (ZARYA)', 'start_utc': '2026-10-03T08:00:00Z',
            'peak_utc': '2026-10-03T08:02:00Z', 'end_utc': '2026-10-03T08:04:00Z',
            'max_elevation_deg': 40.0, 'azimuth_at_peak_deg': 120.0,
            'epoch_utc': '2026-10-02T20:00:00Z',
        }
        with patch.object(server, 'get_satellites', return_value=(config, object(), [fake_satellite])), \
             patch.object(server, 'compute_passes', return_value=[sample_pass]) as compute:
            response = self.client.post('/api/passes', json={
                'name': 'Campinas, SP', 'latitude': -22.9056,
                'longitude': -47.0596, 'timezone': 'America/Sao_Paulo',
                'satellite_ids': ['25544']
            })
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertEqual(body['location']['name'], 'Campinas, SP')
        self.assertEqual(body['location']['timezone'], 'America/Sao_Paulo')
        self.assertEqual(body['passes'], [sample_pass])
        self.assertEqual(compute.call_count, 1)
        passed_location = compute.call_args.args[-1]
        self.assertAlmostEqual(passed_location['latitude'], -22.9056)
        self.assertAlmostEqual(passed_location['longitude'], -47.0596)

    def test_lists_serial_ports(self):
        ports = [{'device': 'COM7', 'description': 'USB Serial'}]
        with patch.object(server, 'list_serial_ports', return_value=ports):
            response = self.client.get('/api/esp32/ports')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['ports'], ports)

    def test_serial_send_transmits_selected_pass_and_returns_ack(self):
        sample_pass = {
            'satellite_id': '25544',
            'start_utc': '2026-10-03T08:00:00Z',
            'peak_utc': '2026-10-03T08:02:00Z',
            'end_utc': '2026-10-03T08:04:00Z',
            'max_elevation_deg': 40.0,
        }
        with patch.object(server, 'list_serial_ports', return_value=[{'device': 'COM7', 'description': 'USB Serial'}]), \
             patch.object(server, 'write_serial_message', return_value='ACK|1|25544|OK') as send:
            response = self.client.post('/api/esp32/send', json={'port': 'COM7', 'pass': sample_pass})
        self.assertEqual(response.status_code, 200, response.get_json())
        body = response.get_json()
        self.assertTrue(body['sent'])
        self.assertEqual(body['ack'], 'ACK|1|25544|OK')
        self.assertEqual(body['message'], 'NEXT|1|25544|2026-10-03T08:00:00Z|2026-10-03T08:02:00Z|2026-10-03T08:04:00Z|40.00')
        send.assert_called_once_with('COM7', body['message'] + '\n', '25544')

    def test_serial_send_rejects_unconnected_port(self):
        sample_pass = {
            'satellite_id': '25544',
            'start_utc': '2026-10-03T08:00:00Z',
            'peak_utc': '2026-10-03T08:02:00Z',
            'end_utc': '2026-10-03T08:04:00Z',
            'max_elevation_deg': 40.0,
        }
        with patch.object(server, 'list_serial_ports', return_value=[]):
            response = self.client.post('/api/esp32/send', json={'port': 'COM7', 'pass': sample_pass})
        self.assertEqual(response.status_code, 400)
        self.assertIn('não aparece como conectada', response.get_json()['error'])

    def test_cloud_serial_routes_direct_user_to_browser_connection(self):
        with patch.dict(os.environ, {'VERCEL': '1'}):
            ports = self.client.get('/api/esp32/ports')
            send = self.client.post('/api/esp32/send', json={})
        self.assertEqual(ports.status_code, 501)
        self.assertIn('Web Serial', ports.get_json()['error'])
        self.assertEqual(send.status_code, 501)
        self.assertIn('botão Conectar ESP32', send.get_json()['error'])


    def test_live_omm_endpoint_serves_iss_snapshot_with_cache(self):
        # B4: isolar a rota do fetcher real e do snapshot versionado.
        # A rota usa server.get_live_omm (importado em server.py); o mock
        # nesse namespace impede qualquer acesso à CelesTrak e qualquer
        # escrita em fase6/data/live_omm_snapshot.json.
        synthetic_payload = {
            'satellite': {'name': 'ISS (ZARYA)', 'object_id': '1998-067A', 'norad_id': '25544'},
            'source': 'CelesTrak GP · OMM CSV',
            'fetched_at_utc': '2026-12-10T00:00:00Z',
            'epoch_utc': '2026-12-09T23:00:00Z',
            'delivery': 'build_snapshot',
            'elements': {'OBJECT_NAME': 'ISS (ZARYA)', 'NORAD_CAT_ID': 25544,
                         'EPOCH': '2026-12-09T23:00:00.000000'},
        }
        with patch.object(server, 'get_live_omm',
                          return_value=(synthetic_payload, 3600)) as get_live_omm_mock, \
             patch('scripts.live_orbit.fetch_live_omm',
                   side_effect=AssertionError('fetcher real da CelesTrak chamado no teste')) as fetcher_mock:
            response = self.client.get('/api/live/omm')
            repeated = self.client.get('/api/live/omm')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload['satellite']['norad_id'], '25544')
        self.assertIn(payload['delivery'], {'build_snapshot', 'live', 'build_snapshot_stale'})
        self.assertIn('s-maxage=', response.headers.get('Cache-Control', ''))
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.get_json()['satellite']['norad_id'], '25544')
        self.assertEqual(get_live_omm_mock.call_count, 2)
        fetcher_mock.assert_not_called()

    def test_dataset_endpoint_refreshes_from_source_and_marks_live(self):
        dataset = {
            'generated_at_utc': '2026-11-28T15:00:00Z',
            'locations': [{'id': 'sp', 'name': 'São Paulo', 'latitude': -23.5, 'longitude': -46.6}],
            'satellites': [{'id': '25544', 'name': 'ISS (ZARYA)', 'epoch_utc': '2026-11-28T14:00:00Z'}],
            'passes': [], 'tracks': [], 'warnings': [],
        }
        with patch.object(server, 'build', return_value=dataset) as build_mock:
            response = self.client.get('/api/dataset')
            cached = self.client.get('/api/dataset')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()['data_delivery'], 'live')
        self.assertIn('source_fetched_at_utc', response.get_json())
        self.assertEqual(cached.get_json()['generated_at_utc'], dataset['generated_at_utc'])
        build_mock.assert_called_once_with(refresh=True)

    def test_dataset_endpoint_uses_stale_snapshot_when_source_fails(self):
        fallback = {
            'generated_at_utc': '2026-11-19T02:39:00Z',
            'locations': [{'id': 'sp'}],
            'satellites': [{'id': '25544'}],
            'passes': [], 'tracks': [],
            'data_delivery': 'build_snapshot_stale',
            'warning': 'A CelesTrak não respondeu; exibindo o último dataset publicado.',
        }
        with patch.object(server, 'build', side_effect=RuntimeError('CelesTrak indisponível')), \
             patch.object(server, '_read_dataset_fallback', return_value={**fallback}):
            response = self.client.get('/api/dataset?refresh=1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['data_delivery'], 'build_snapshot_stale')
        self.assertIn('warning', response.get_json())

    def test_dataset_endpoint_returns_503_without_source_or_snapshot(self):
        with patch.object(server, 'build', side_effect=RuntimeError('CelesTrak indisponível')), \
             patch.object(server, '_read_dataset_fallback', side_effect=RuntimeError('sem snapshot')):
            response = self.client.get('/api/dataset?refresh=1')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()['code'], 'dataset_unavailable')

    def test_live_view_assets_are_served(self):
        home = self.client.get('/')
        module = self.client.get('/assets/live-orbit.js')
        math = self.client.get('/assets/live-orbit-math.mjs')
        trajectory = self.client.get('/assets/trajectory.mjs')
        self.assertEqual(home.status_code, 200)
        self.assertIn(b'Posi', home.data)
        self.assertEqual(module.status_code, 200)
        self.assertIn(b'/api/live/omm', module.data)
        self.assertEqual(math.status_code, 200)
        self.assertIn(b'classifyElementAge', math.data)
        self.assertEqual(trajectory.status_code, 200)
        self.assertIn(b'splitAtAntimeridian', trajectory.data)

    def test_security_headers_are_present(self):
        response = self.client.get('/')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response.headers['X-Frame-Options'], 'SAMEORIGIN')
        self.assertEqual(response.headers['Referrer-Policy'], 'strict-origin-when-cross-origin')

    def test_oversized_json_payload_is_rejected(self):
        response = self.client.post('/api/geocode', json={'query': 'x' * (1024 * 1024)})
        self.assertEqual(response.status_code, 413)

if __name__ == '__main__':
    unittest.main()
