"""Missão 06: conformidade CelesTrak — CSV, gzip, gate 2 h, erros, fallback.

Todos os testes usam mocks/fixtures e contam chamadas ao provedor.
Nenhuma requisição real é feita.
"""
from __future__ import annotations

import gzip
import json
import socket
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.client import RemoteDisconnected
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from scripts import build_dataset
from scripts.celestrak import (
    ISS_GATE_KEY, STATIONS_GATE_KEY, CelestrakError, TransferGate,
    decode_response_body, fetch_omm_csv, parse_omm_csv,
)
from scripts.live_orbit import LiveOmmUnavailable, get_live_omm, make_omm_payload

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
HEADER = ("OBJECT_NAME,OBJECT_ID,EPOCH,MEAN_MOTION,ECCENTRICITY,INCLINATION,"
          "RA_OF_ASC_NODE,ARG_OF_PERICENTER,MEAN_ANOMALY,EPHEMERIS_TYPE,"
          "CLASSIFICATION_TYPE,NORAD_CAT_ID,ELEMENT_SET_NO,REV_AT_EPOCH,"
          "BSTAR,MEAN_MOTION_DOT,MEAN_MOTION_DDOT")
ROW = ("ISS (ZARYA),1998-067A,2026-12-11T10:00:00.000000,15.49454822,"
       "0.00073878,51.6316,257.4339,38.9132,321.2387,0,U,25544,999,59564,"
       "0.00023055374,0.00012483,0")
CSV_TEXT = HEADER + "\n" + ROW + "\n"
URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=STATIONS&FORMAT=CSV"


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._body, self.status, self.headers = body, status, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, amt=-1):
        if amt is None or amt < 0:
            body, self._body = self._body, b""
            return body
        body, self._body = self._body[:amt], self._body[amt:]
        return body


def opener_returning(body: bytes, headers: dict | None = None):
    calls = []

    def opener(request, timeout=None):
        calls.append(request)
        return FakeResponse(body, headers=headers)

    return opener, calls


def opener_raising(exc: BaseException):
    calls = []

    def opener(request, timeout=None):
        calls.append(request)
        raise exc

    return opener, calls


class CsvParsingTests(unittest.TestCase):
    def test_valid_csv_typed_and_preserves_epoch_and_id(self):
        records = parse_omm_csv(CSV_TEXT)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)
        self.assertEqual(records[0]["EPOCH"], "2026-12-11T10:00:00.000000")
        self.assertAlmostEqual(records[0]["MEAN_MOTION"], 15.49454822)

    def test_json_csv_equivalence_with_fixture(self):
        fixture = json.loads((ROOT / "data" / "source_omm.json").read_text(encoding="utf-8"))
        record = fixture[0]
        row = ",".join("" if record.get(f) is None else str(record[f])
                       for f in HEADER.split(","))
        parsed = parse_omm_csv(HEADER + "\n" + row + "\n")[0]
        for field in HEADER.split(","):
            self.assertEqual(parsed[field], record[field], field)

    def test_empty_and_malformed_csv_rejected(self):
        for bad in ("", "   ", HEADER + "\n", "a,b,c\n1,2,3\n",
                    HEADER + "\n" + ROW.replace("15.49454822", "abc") + "\n"):
            with self.assertRaises(ValueError):
                parse_omm_csv(bad)

    def test_missing_required_and_empty_optional(self):
        with self.assertRaises(ValueError):
            parse_omm_csv(HEADER + "\n" + ROW.replace(",25544,", ",,") + "\n")
        optional_empty = ROW.replace(",999,", ",,")  # ELEMENT_SET_NO vazio
        records = parse_omm_csv(HEADER + "\n" + optional_empty + "\n")
        self.assertIsNone(records[0]["ELEMENT_SET_NO"])

    def test_long_ids_not_truncated(self):
        for norad in ("123456", "123456789"):
            records = parse_omm_csv(HEADER + "\n" + ROW.replace("25544", norad) + "\n")
            self.assertEqual(records[0]["NORAD_CAT_ID"], int(norad))


class GzipTests(unittest.TestCase):
    def test_plain_and_gzip_and_missing_header(self):
        self.assertEqual(decode_response_body(b"abc", None), "abc")
        self.assertEqual(decode_response_body(gzip.compress(b"abc"), "gzip"), "abc")
        self.assertEqual(decode_response_body(b"abc", "identity"), "abc")

    def test_invalid_gzip_and_empty_rejected(self):
        with self.assertRaises(ValueError):
            decode_response_body(b"not-gzip", "gzip")
        with self.assertRaises(ValueError):
            decode_response_body(b"", None)
        with self.assertRaises(ValueError):
            decode_response_body(gzip.compress(b""), "gzip")


class FetchGateTests(unittest.TestCase):
    def _fetch(self, opener, gate, now=NOW, key="STATIONS:test"):
        return fetch_omm_csv(URL, key=key, user_agent="GeoPass-test",
                             opener=opener, now=now, gate=gate)

    def test_success_then_second_transfer_blocked_for_two_hours(self):
        opener, calls = opener_returning(CSV_TEXT.encode())
        gate = TransferGate()
        self.assertEqual(len(self._fetch(opener, gate)), 1)
        with self.assertRaises(CelestrakError) as ctx:
            self._fetch(opener, gate, now=NOW + timedelta(hours=1))
        self.assertEqual(ctx.exception.error_class, "local_rate_limit")
        self.assertEqual(len(calls), 1)  # nenhuma segunda transferência
        self._fetch(opener, gate, now=NOW + timedelta(hours=2, minutes=1))
        self.assertEqual(len(calls), 2)

    def test_gzip_response_and_accept_encoding_header(self):
        opener, calls = opener_returning(gzip.compress(CSV_TEXT.encode()),
                                         {"Content-Encoding": "gzip"})
        records = self._fetch(opener, TransferGate())
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)
        self.assertEqual(calls[0].get_header("Accept-encoding"), "gzip")

    def test_http_error_classes_stop_without_retry(self):
        expected = {301: "redirect", 403: "blocked", 404: "not_found",
                    429: "rate_limited", 500: "server_busy", 503: "server_busy"}
        for status, error_class in expected.items():
            opener, calls = opener_raising(
                HTTPError(URL, status, "erro", hdrs=None, fp=None))
            gate = TransferGate()
            with self.assertRaises(CelestrakError) as ctx:
                self._fetch(opener, gate)
            self.assertEqual(ctx.exception.error_class, error_class, status)
            self.assertIsNotNone(ctx.exception.next_allowed_utc)
            with self.assertRaises(CelestrakError):  # sem retry imediato
                self._fetch(opener, gate, now=NOW + timedelta(minutes=1))
            self.assertEqual(len(calls), 1, status)

    def test_server_busy_cooldown_is_at_least_15_minutes(self):
        opener, _ = opener_raising(HTTPError(URL, 503, "erro", hdrs=None, fp=None))
        with self.assertRaises(CelestrakError) as ctx:
            self._fetch(opener, TransferGate())
        self.assertGreaterEqual(ctx.exception.next_allowed_utc - NOW,
                                timedelta(minutes=15))

    def test_transport_error_classes(self):
        cases = [
            (URLError(socket.gaierror("dns")), "dns"),
            (URLError(RemoteDisconnected("fechou")), "connection_closed"),
            (URLError(TimeoutError("lento")), "timeout"),
            (TimeoutError("lento"), "timeout"),
        ]
        for exc, error_class in cases:
            opener, calls = opener_raising(exc)
            with self.assertRaises(CelestrakError) as ctx:
                self._fetch(opener, TransferGate())
            self.assertEqual(ctx.exception.error_class, error_class)
            self.assertEqual(len(calls), 1)

    def test_invalid_payload_rejected_and_gate_records_failure(self):
        opener, calls = opener_returning(b"<html>erro</html>")
        gate = TransferGate()
        with self.assertRaises(CelestrakError) as ctx:
            self._fetch(opener, gate)
        self.assertEqual(ctx.exception.error_class, "invalid_payload")
        self.assertIsNone(gate.state("STATIONS:test").get("last_success_utc"))

    def test_concurrent_calls_single_transfer(self):
        gate = TransferGate()
        opener, calls = opener_returning(CSV_TEXT.encode())
        results, errors = [], []

        def worker():
            try:
                results.append(self._fetch(opener, gate))
            except CelestrakError as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 3)

    def test_datasets_isolated(self):
        opener, calls = opener_returning(CSV_TEXT.encode())
        gate = TransferGate()
        self._fetch(opener, gate, key=STATIONS_GATE_KEY)
        self._fetch(opener, gate, key=ISS_GATE_KEY)  # outro conjunto: liberado
        self.assertEqual(len(calls), 2)


class FetchOmmSnapshotTests(unittest.TestCase):
    CONFIG = {"celestrak_group": "STATIONS", "cache_hours": 12}

    def _setup(self, tmp: str, *, snapshot_age_hours: float | None):
        cache = Path(tmp) / "source_omm.json"
        if snapshot_age_hours is not None:
            records = parse_omm_csv(CSV_TEXT)
            cache.write_text(json.dumps(records), encoding="utf-8")
            fetched = NOW - timedelta(hours=snapshot_age_hours)
            (Path(tmp) / "source_omm.meta.json").write_text(json.dumps({
                "dataset": "STATIONS",
                "last_success_utc": fetched.isoformat().replace("+00:00", "Z"),
                "next_allowed_utc": (fetched + timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
            }), encoding="utf-8")
        return cache

    def test_refresh_within_cycle_serves_snapshot_without_transfer(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._setup(tmp, snapshot_age_hours=1)
            opener, calls = opener_returning(CSV_TEXT.encode())
            records, source = build_dataset.fetch_omm(
                self.CONFIG, refresh=True, now=NOW, opener=opener,
                gate=TransferGate(), cache_path=cache)
        self.assertEqual(len(calls), 0)
        self.assertIn("cache local", source)
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)

    def test_refresh_after_cycle_transfers_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._setup(tmp, snapshot_age_hours=3)
            opener, calls = opener_returning(CSV_TEXT.encode())
            records, source = build_dataset.fetch_omm(
                self.CONFIG, refresh=True, now=NOW, opener=opener,
                gate=TransferGate(), cache_path=cache)
            meta = json.loads((Path(tmp) / "source_omm.meta.json").read_text())
        self.assertEqual(len(calls), 1)
        self.assertIn("FORMAT=CSV", source)
        self.assertIsNotNone(meta["last_success_utc"])

    def test_failure_preserves_and_serves_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._setup(tmp, snapshot_age_hours=5)
            before = cache.read_text(encoding="utf-8")
            opener, calls = opener_raising(URLError(RemoteDisconnected("fechou")))
            records, source = build_dataset.fetch_omm(
                self.CONFIG, refresh=True, now=NOW, opener=opener,
                gate=TransferGate(), cache_path=cache)
            self.assertEqual(cache.read_text(encoding="utf-8"), before)
        self.assertEqual(len(calls), 1)
        self.assertIn("fallback", source)
        self.assertEqual(records[0]["NORAD_CAT_ID"], 25544)

    def test_failure_without_snapshot_raises_controlled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._setup(tmp, snapshot_age_hours=None)
            opener, _ = opener_raising(HTTPError(URL, 403, "bloqueio", hdrs=None, fp=None))
            with self.assertRaises(RuntimeError):
                build_dataset.fetch_omm(self.CONFIG, refresh=True, now=NOW,
                                        opener=opener, gate=TransferGate(),
                                        cache_path=cache)

    def test_cold_start_seeded_from_snapshot_meta(self):
        # Nova instância (gate vazio) + metadados em disco: sem transferência.
        with tempfile.TemporaryDirectory() as tmp:
            cache = self._setup(tmp, snapshot_age_hours=0.5)
            opener, calls = opener_returning(CSV_TEXT.encode())
            build_dataset.fetch_omm(self.CONFIG, refresh=True, now=NOW,
                                    opener=opener, gate=TransferGate(),
                                    cache_path=cache)
        self.assertEqual(len(calls), 0)


class LiveOmmGateTests(unittest.TestCase):
    RECORD = parse_omm_csv(CSV_TEXT)[0]

    def _snapshot(self, path: Path, fetched_at: datetime):
        payload = make_omm_payload(self.RECORD, fetched_at_utc=fetched_at,
                                   delivery="build_snapshot")
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_failure_then_no_immediate_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            self._snapshot(path, NOW - timedelta(hours=8))
            gate = TransferGate()
            fetcher = Mock(side_effect=LiveOmmUnavailable(
                "sem rede", error_class="connection_closed"))
            payload, _ = get_live_omm(path, now=NOW, fetcher=fetcher, gate=gate)
            self.assertEqual(payload["delivery"], "build_snapshot_stale")
            payload2, _ = get_live_omm(path, now=NOW + timedelta(minutes=2),
                                       fetcher=fetcher, gate=gate)
            self.assertEqual(payload2["delivery"], "build_snapshot_stale")
            self.assertEqual(fetcher.call_count, 1)  # sem retry imediato


class UnifiedGateKeyTests(unittest.TestCase):
    """Revisão pré-push: uma única chave de gate por conjunto."""

    def test_iss_operations_share_one_gate_key(self):
        # Falha registrada via get_live_omm bloqueia o fetcher padrão,
        # pois ambos usam ISS_GATE_KEY (antes: "ISS:{path}" x "ISS").
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            record = parse_omm_csv(CSV_TEXT)[0]
            path.write_text(json.dumps(make_omm_payload(
                record, fetched_at_utc=NOW - timedelta(hours=8),
                delivery="build_snapshot")), encoding="utf-8")
            gate = TransferGate()
            fetcher = Mock(side_effect=LiveOmmUnavailable(
                "sem rede", error_class="connection_closed"))
            get_live_omm(path, now=NOW, fetcher=fetcher, gate=gate)
            self.assertEqual(list(gate._state), [ISS_GATE_KEY])
            opener, calls = opener_returning(CSV_TEXT.encode())
            with self.assertRaises(CelestrakError):
                fetch_omm_csv(URL, key=ISS_GATE_KEY, user_agent="GeoPass-test",
                              opener=opener, now=NOW + timedelta(minutes=2),
                              gate=gate)
            self.assertEqual(len(calls), 0)

    def test_stations_operations_share_one_gate_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "source_omm.json"
            opener, calls = opener_returning(CSV_TEXT.encode())
            gate = TransferGate()
            build_dataset.fetch_omm(
                {"celestrak_group": "STATIONS", "cache_hours": 12},
                refresh=True, now=NOW, opener=opener, gate=gate,
                cache_path=cache)
            self.assertEqual(list(gate._state), [STATIONS_GATE_KEY])
            # Segunda chamada (refresh repetido) não transfere de novo.
            build_dataset.fetch_omm(
                {"celestrak_group": "STATIONS", "cache_hours": 12},
                refresh=True, now=NOW + timedelta(minutes=5), opener=opener,
                gate=gate, cache_path=cache)
            self.assertEqual(len(calls), 1)

    def test_frontend_uses_canonical_urls_without_cache_buster(self):
        live = (ROOT / "web" / "assets" / "live-orbit.js").read_text(encoding="utf-8")
        app = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("refresh=1", live)
        self.assertNotIn("no-store", live)
        self.assertNotIn("no-store", app)
        self.assertIn("readJson('/api/live/omm')", live)
        self.assertIn("fetch('/api/dataset'", app)


if __name__ == "__main__":
    unittest.main()
