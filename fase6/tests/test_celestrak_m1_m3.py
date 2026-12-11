"""Regressão M1–M3 (auditoria 06.3): redirect real, TTL de fallback, limites.

Sem rede externa: M1 usa servidor HTTP local em 127.0.0.1 exercitando o
opener de produção; M2/M3 usam mocks/fixtures e contam chamadas.
"""
from __future__ import annotations

import gzip
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import server
from scripts import build_dataset
from scripts.celestrak import (
    MAX_DECOMPRESSED_BYTES, MAX_RESPONSE_BYTES, CelestrakError, TransferGate,
    decode_response_body, fetch_omm_csv, parse_omm_csv,
)
from tests.test_celestrak import CSV_TEXT, NOW, opener_returning

URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=STATIONS&FORMAT=CSV"


class _Handler(BaseHTTPRequestHandler):
    hits: list[str] = []
    redirect_code = 301

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/ok":
            body = CSV_TEXT.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/redir":
            self.send_response(type(self).redirect_code)
            self.send_header("Location", "/target")
            self.end_headers()
        else:  # /target: nunca deve ser acessado
            self.send_response(200)
            self.end_headers()
            self.wfile.write(CSV_TEXT.encode())

    def log_message(self, *args):
        pass


class RedirectRealOpenerTests(unittest.TestCase):
    """M1: opener de produção não segue 301/302/307/308."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_redirects_not_followed_and_gate_blocks_retry(self):
        for code in (301, 302, 307, 308):
            _Handler.hits = []
            _Handler.redirect_code = code
            gate = TransferGate()
            with self.assertRaises(CelestrakError) as ctx:
                # Sem opener injetado: exercita build_celestrak_opener().
                fetch_omm_csv(self._url("/redir"), key="STATIONS",
                              user_agent="GeoPass-test", now=NOW, gate=gate)
            self.assertEqual(ctx.exception.error_class, "redirect", code)
            self.assertEqual(ctx.exception.status, code)
            self.assertEqual(_Handler.hits, ["/redir"], code)  # /target intacto
            self.assertEqual(gate.state("STATIONS")["last_error_class"], "redirect")
            with self.assertRaises(CelestrakError) as ctx2:
                fetch_omm_csv(self._url("/redir"), key="STATIONS",
                              user_agent="GeoPass-test",
                              now=NOW + timedelta(minutes=1), gate=gate)
            self.assertEqual(ctx2.exception.error_class, "local_rate_limit")
            self.assertEqual(_Handler.hits, ["/redir"], code)  # sem nova tentativa

    def test_200_via_production_opener_still_works(self):
        _Handler.hits = []
        records = fetch_omm_csv(self._url("/ok"), key="STATIONS",
                                user_agent="GeoPass-test", now=NOW,
                                gate=TransferGate())
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)
        self.assertEqual(_Handler.hits, ["/ok"])


class PayloadLimitTests(unittest.TestCase):
    """M3: limites de leitura e descompressão."""

    def _fetch(self, opener, gate):
        return fetch_omm_csv(URL, key="STATIONS", user_agent="GeoPass-test",
                             opener=opener, now=NOW, gate=gate)

    def test_valid_csv_and_gzip_below_limits_accepted(self):
        opener, _ = opener_returning(CSV_TEXT.encode())
        self.assertEqual(self._fetch(opener, TransferGate())[0]["NORAD_CAT_ID"], 25544)
        opener, _ = opener_returning(gzip.compress(CSV_TEXT.encode()),
                                     {"Content-Encoding": "gzip"})
        self.assertEqual(self._fetch(opener, TransferGate())[0]["NORAD_CAT_ID"], 25544)

    def test_received_above_limit_rejected_and_gate_blocks_retry(self):
        opener, calls = opener_returning(b"x" * (MAX_RESPONSE_BYTES + 1))
        gate = TransferGate()
        with self.assertRaises(CelestrakError) as ctx:
            self._fetch(opener, gate)
        self.assertEqual(ctx.exception.error_class, "invalid_payload")
        with self.assertRaises(CelestrakError):
            self._fetch(opener, gate)
        self.assertEqual(len(calls), 1)  # gate impede repetição

    def test_compressed_above_limit_rejected(self):
        body = b"\x1f\x8b" + b"0" * MAX_RESPONSE_BYTES
        with self.assertRaises(ValueError):
            decode_response_body(body, "gzip")

    def test_gzip_expansion_above_limit_rejected(self):
        bomb = gzip.compress(b"0" * (MAX_DECOMPRESSED_BYTES + 1))
        self.assertLess(len(bomb), MAX_RESPONSE_BYTES)  # pequeno comprimido
        with self.assertRaises(ValueError):
            decode_response_body(bomb, "gzip")
        opener, _ = opener_returning(bomb, {"Content-Encoding": "gzip"})
        with self.assertRaises(CelestrakError) as ctx:
            self._fetch(opener, TransferGate())
        self.assertEqual(ctx.exception.error_class, "invalid_payload")

    def test_truncated_gzip_and_empty_rejected(self):
        with self.assertRaises(ValueError):
            decode_response_body(gzip.compress(CSV_TEXT.encode())[:10], "gzip")
        with self.assertRaises(ValueError):
            decode_response_body(b"", None)
        opener, _ = opener_returning(b"")
        with self.assertRaises(CelestrakError):
            self._fetch(opener, TransferGate())

    def test_rejection_preserves_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "source_omm.json"
            cache.write_text(json.dumps(parse_omm_csv(CSV_TEXT)), encoding="utf-8")
            fetched = NOW - timedelta(hours=5)
            (Path(tmp) / "source_omm.meta.json").write_text(json.dumps({
                "dataset": "STATIONS",
                "last_success_utc": fetched.isoformat().replace("+00:00", "Z"),
                "next_allowed_utc": (fetched + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
            }), encoding="utf-8")
            before = cache.read_text(encoding="utf-8")
            opener, calls = opener_returning(
                gzip.compress(b"0" * (MAX_DECOMPRESSED_BYTES + 1)),
                {"Content-Encoding": "gzip"})
            records, source = build_dataset.fetch_omm(
                {"celestrak_group": "STATIONS", "cache_hours": 12},
                refresh=True, now=NOW, opener=opener, gate=TransferGate(),
                cache_path=cache)
            self.assertEqual(cache.read_text(encoding="utf-8"), before)
        self.assertEqual(len(calls), 1)
        self.assertIn("fallback", source)
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)


def _dataset(delivery, source):
    return {
        "generated_at_utc": "2026-12-11T10:00:00Z",
        "locations": [{"id": "sp"}],
        "satellites": [{"id": "25544", "epoch_utc": "2026-12-11T09:00:00Z",
                        "element_age_hours": 1.0, "element_freshness": "recent"}],
        "passes": [], "tracks": [], "warnings": [],
        "data_delivery": delivery, "data_source": source,
        "freshness_summary": {"status": "recent", "max_age_hours": 1.0},
    }


class DatasetFallbackTtlTests(unittest.TestCase):
    """M2: TTL curto só para fallback; atualizado mantém 2 h."""

    def setUp(self):
        server._dataset_cache = None
        self.client = server.app.test_client()

    def tearDown(self):
        server._dataset_cache = None

    def test_updated_response_normal_ttl(self):
        with patch.object(server, "build",
                          return_value=_dataset("live", "https://celestrak.org/x")):
            response = self.client.get("/api/dataset")
        self.assertIn("s-maxage=7200", response.headers["Cache-Control"])
        self.assertIn("source_fetched_at_utc", response.get_json())

    def test_cycle_cache_snapshot_normal_ttl(self):
        with patch.object(server, "build", return_value=_dataset(
                "snapshot", "cache local (1.0 h; ciclo CelesTrak de 2 h)")):
            response = self.client.get("/api/dataset")
        self.assertIn("s-maxage=7200", response.headers["Cache-Control"])

    def test_cooldown_fallback_short_ttl_and_metadata(self):
        with patch.object(server, "build", return_value=_dataset(
                "snapshot", "snapshot anterior de 5.0 h atrás (fallback: local_rate_limit)")):
            response = self.client.get("/api/dataset")
        self.assertEqual(response.headers["Cache-Control"],
                         f"public, s-maxage={server.DATASET_FALLBACK_CACHE_TTL_SECONDS}")
        body = response.get_json()
        self.assertIn("warning", body)
        self.assertNotIn("source_fetched_at_utc", body)  # não rotula como novo
        self.assertEqual(body["satellites"][0]["element_age_hours"], 1.0)

    def test_provider_error_fallback_short_ttl(self):
        with patch.object(server, "build", return_value=_dataset(
                "snapshot", "snapshot anterior de 5.0 h atrás (fallback: server_busy)")):
            response = self.client.get("/api/dataset")
        self.assertIn(f"s-maxage={server.DATASET_FALLBACK_CACHE_TTL_SECONDS}",
                      response.headers["Cache-Control"])
        self.assertNotIn("7200", response.headers["Cache-Control"])

    def test_local_fallback_short_ttl(self):
        fallback = _dataset("build_snapshot_stale", "build")
        fallback["warning"] = "A CelesTrak não respondeu; exibindo o último dataset publicado."
        with patch.object(server, "build", side_effect=RuntimeError("falha")), \
             patch.object(server, "_read_dataset_fallback", return_value=fallback):
            response = self.client.get("/api/dataset")
        self.assertIn(f"s-maxage={server.DATASET_FALLBACK_CACHE_TTL_SECONDS}",
                      response.headers["Cache-Control"])
        self.assertEqual(response.get_json()["data_delivery"], "build_snapshot_stale")
        self.assertIn("warning", response.get_json())

    def test_fallback_memory_cache_expires_and_recovery_restores_ttl(self):
        fallback = _dataset("snapshot",
                            "snapshot anterior (fallback: connection_closed)")
        with patch.object(server, "build", return_value=fallback) as build_mock:
            self.client.get("/api/dataset")
            self.client.get("/api/dataset")  # memória: sem novo build
            self.assertEqual(build_mock.call_count, 1)
            # Expira o TTL curto do fallback em memória.
            cached_at, result, is_fallback = server._dataset_cache
            self.assertTrue(is_fallback)
            server._dataset_cache = (
                cached_at - server.DATASET_FALLBACK_CACHE_TTL_SECONDS - 1,
                result, is_fallback)
        with patch.object(server, "build",
                          return_value=_dataset("live", "https://celestrak.org/x")):
            response = self.client.get("/api/dataset")
        self.assertIn("s-maxage=7200", response.headers["Cache-Control"])
        self.assertEqual(response.get_json()["data_delivery"], "live")


if __name__ == "__main__":
    unittest.main()
