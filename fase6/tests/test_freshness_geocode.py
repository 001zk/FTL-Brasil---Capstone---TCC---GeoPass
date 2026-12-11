"""Regressão Missão 03: frescor por época real e erros do Nominatim."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import server
from scripts import build_dataset
from scripts.celestrak import TransferGate
from scripts.freshness import classify_freshness, freshness_notice, summarize_freshness

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


class FreshnessTests(unittest.TestCase):
    def test_recent_aging_old(self):
        self.assertEqual(classify_freshness(NOW - timedelta(hours=2), NOW)["status"], "recent")
        self.assertEqual(classify_freshness(NOW - timedelta(hours=24), NOW)["status"], "recent")
        self.assertEqual(classify_freshness(NOW - timedelta(hours=50), NOW)["status"], "aging")
        self.assertEqual(classify_freshness(NOW - timedelta(hours=72), NOW)["status"], "aging")
        self.assertEqual(classify_freshness(NOW - timedelta(days=22), NOW)["status"], "old")

    def test_missing_invalid_future_epoch(self):
        self.assertEqual(classify_freshness(None, NOW)["status"], "unknown")
        self.assertEqual(classify_freshness("", NOW)["status"], "unknown")
        self.assertEqual(classify_freshness("não-é-data", NOW)["status"], "invalid")
        self.assertEqual(classify_freshness(NOW + timedelta(hours=2), NOW)["status"], "invalid")
        self.assertEqual(classify_freshness(NOW + timedelta(minutes=2), NOW)["status"], "recent")

    def test_mixed_ages_summary_and_notice_never_says_current(self):
        items = [classify_freshness(NOW - timedelta(hours=1), NOW),
                 classify_freshness(NOW - timedelta(days=22), NOW)]
        summary = summarize_freshness(items)
        self.assertEqual(summary["status"], "old")
        self.assertAlmostEqual(summary["max_age_hours"], 22 * 24, places=1)
        notice = freshness_notice(summary)
        self.assertIn("antigos", notice)
        self.assertNotIn("elementos orbitais atuais", notice)

    def test_cache_mtime_recent_but_epoch_22_days_old(self):
        """Cenário central: arquivo novo, época antiga => nunca 'atual'."""
        record = {"NORAD_CAT_ID": 25544, "OBJECT_NAME": "ISS (ZARYA)",
                  "EPOCH": (NOW - timedelta(days=22)).strftime("%Y-%m-%dT%H:%M:%S")}
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "source_omm.json"
            cache.write_text(json.dumps([record]), encoding="utf-8")
            os.utime(cache, None)  # mtime = agora
            with patch.object(build_dataset, "CACHE_PATH", cache):
                records, source = build_dataset.fetch_omm({"cache_hours": 12})
        self.assertIn("cache local", source)
        info = classify_freshness(records[0]["EPOCH"], NOW)
        self.assertEqual(info["status"], "old")
        self.assertAlmostEqual(info["age_hours"], 22 * 24, places=1)

    def test_cache_mtime_old_but_epoch_recent_refetches(self):
        record = {"NORAD_CAT_ID": 25544,
                  "EPOCH": (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")}
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "source_omm.json"
            cache.write_text(json.dumps([record]), encoding="utf-8")
            old = (NOW - timedelta(days=3)).timestamp()
            os.utime(cache, (old, old))
            csv_body = (
                'OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,'
                'RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,'
                'CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,'
                'BSTAR,MEAN_MOTION_DOT,MEAN_MOTION_DDOT\n'
                f"ISS (ZARYA),1998-067A,{record['EPOCH']},15.5,0.001,51.6,"
                '10,20,30,0,U,25544,999,1,0.0001,0.0001,0\n'
            ).encode()
            class Resp:
                headers = {}
                status = 200
                def __enter__(self): return self
                def __exit__(self, *a): return False
                _rest = csv_body
                def read(self, amt=-1):
                    if amt is None or amt < 0:
                        body, self._rest = self._rest, b""
                        return body
                    body, self._rest = self._rest[:amt], self._rest[amt:]
                    return body
            with patch.object(build_dataset, "CACHE_PATH", cache):
                records, source = build_dataset.fetch_omm(
                    {"cache_hours": 12, "celestrak_group": "STATIONS"},
                    opener=lambda request, timeout=None: Resp(),
                    gate=TransferGate())
        self.assertNotIn("cache local", source)
        self.assertEqual(classify_freshness(records[0]["EPOCH"], NOW)["status"], "recent")


class PassesFreshnessEndpointTests(unittest.TestCase):
    def setUp(self):
        server._pass_cache.clear()
        self.client = server.app.test_client()

    def _call(self, epoch_iso):
        fake = SimpleNamespace(name="ISS (ZARYA)", model=SimpleNamespace(satnum=25544))
        sample = {"location_id": "custom", "satellite_id": "25544",
                  "satellite_name": "ISS (ZARYA)", "start_utc": "2026-12-11T08:00:00Z",
                  "peak_utc": "2026-12-11T08:02:00Z", "end_utc": "2026-12-11T08:04:00Z",
                  "max_elevation_deg": 40.0, "azimuth_at_peak_deg": 120.0,
                  "epoch_utc": epoch_iso}
        config = {"interval_hours": 24, "pass_min_elevation_deg": 10.0}
        with patch.object(server, "get_satellites",
                          return_value=(config, object(), [fake])), \
             patch.object(server, "compute_passes", return_value=[dict(sample)]):
            return self.client.post("/api/passes", json={
                "latitude": -21.75, "longitude": -41.32,
                "timezone": "America/Sao_Paulo", "satellite_ids": ["25544"]})

    def test_old_elements_not_called_current(self):
        epoch = (datetime.now(timezone.utc) - timedelta(days=22)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = self._call(epoch).get_json()
        self.assertEqual(body["freshness_summary"]["status"], "old")
        self.assertIn("antigos", body["notice"])
        self.assertNotIn("elementos orbitais atuais", body["notice"])
        self.assertEqual(body["passes"][0]["element_freshness"], "old")
        self.assertGreater(body["passes"][0]["element_age_hours"], 500)

    def test_recent_elements_notice(self):
        epoch = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = self._call(epoch).get_json()
        self.assertEqual(body["freshness_summary"]["status"], "recent")
        self.assertIn("recentes", body["notice"])

    def test_epoch_update_invalidates_pass_cache(self):
        old = (datetime.now(timezone.utc) - timedelta(days=22)).strftime("%Y-%m-%dT%H:%M:%SZ")
        new = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        first = self._call(old).get_json()
        second = self._call(new).get_json()  # dentro dos 180 s, época nova
        self.assertEqual(first["freshness_summary"]["status"], "old")
        self.assertEqual(second["freshness_summary"]["status"], "recent")


class FakeResponse:
    def __init__(self, body: bytes):
        self.body = body
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.body


class GeocodeTests(unittest.TestCase):
    def setUp(self):
        server._pass_cache.clear()
        self.client = server.app.test_client()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_patch = patch.object(
            server, "GEOCODE_CACHE_PATH", Path(self.tmp.name) / "cache.json")
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def _post(self, side_effect=None, body=None, query="Campos dos Goytacazes"):
        effect = side_effect if side_effect is not None else FakeResponse(body)
        with patch.object(server, "urlopen", side_effect=effect) as mock:
            if not isinstance(effect, Exception) and not callable(effect):
                mock.side_effect = None
                mock.return_value = effect
            return self.client.post("/api/geocode", json={"query": query})

    def test_valid_with_and_without_results(self):
        rows = [{"display_name": "Campos, RJ", "lat": "-21.75", "lon": "-41.32",
                 "address": {"country_code": "br"}}]
        r = self._post(body=json.dumps(rows).encode())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["results"]), 1)
        r = self._post(body=b"[]", query="Lugar Inexistente XYZ")
        self.assertEqual((r.status_code, r.get_json()["results"]), (200, []))

    def test_short_and_long_query_are_400(self):
        self.assertEqual(self.client.post(
            "/api/geocode", json={"query": "x"}).status_code, 400)
        self.assertEqual(self.client.post(
            "/api/geocode", json={"query": "a" * 121}).status_code, 400)

    def test_html_and_malformed_and_empty_are_502_without_parser_detail(self):
        for body in (b"<html>erro</html>", b"{quebrado", b"", b"\xff\xfe"):
            r = self._post(body=body, query=f"Cidade {len(body)} teste")
            self.assertEqual(r.status_code, 502, body)
            text = r.get_data(as_text=True)
            self.assertNotIn("Expecting value", text)
            self.assertNotIn("line 1", text)

    def test_wrong_structure_502_and_bad_rows_skipped(self):
        r = self._post(body=b'{"erro": true}', query="Estrutura Errada")
        self.assertEqual(r.status_code, 502)
        rows = [{"display_name": "Sem lat", "lon": "-41"},
                {"display_name": "Lon inválida", "lat": "-21", "lon": "999"},
                {"display_name": "Ok", "lat": "-21.75", "lon": "-41.32"}]
        r = self._post(body=json.dumps(rows).encode(), query="Linhas Mistas")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["name"] for x in r.get_json()["results"]], ["Ok"])

    def test_http_429_503_timeout_connection(self):
        for code, expected in ((429, 503), (503, 503), (500, 502)):
            err = HTTPError("url", code, "x", None, None)
            r = self._post(side_effect=err, query=f"Cidade HTTP {code}")
            self.assertEqual(r.status_code, expected, code)
        r = self._post(side_effect=URLError(TimeoutError("t")), query="Cidade Timeout")
        self.assertEqual(r.status_code, 504)
        r = self._post(side_effect=URLError("conexão recusada"), query="Cidade Conexao")
        self.assertEqual(r.status_code, 502)

    def test_valid_after_failure_not_cached(self):
        r = self._post(side_effect=URLError("fora"), query="Cidade Recupera")
        self.assertEqual(r.status_code, 502)
        rows = [{"display_name": "Recuperou", "lat": "-21", "lon": "-41"}]
        r = self._post(body=json.dumps(rows).encode(), query="Cidade Recupera")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["results"]), 1)


if __name__ == "__main__":
    unittest.main()
