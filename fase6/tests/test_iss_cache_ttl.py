from __future__ import annotations
import json, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server
from scripts.celestrak import TransferGate
from scripts.live_orbit import LiveOmmUnavailable, get_live_omm, make_omm_payload, ttl_capped_by_epoch
FIXTURE = json.loads((ROOT/"tests"/"fixtures"/"iss_omm_sample.json").read_text())
RECORD = FIXTURE["elements"]
NOW = datetime(2026,12,11,12,0,tzinfo=timezone.utc)
def rec(epoch): return dict(RECORD, EPOCH=epoch.strftime("%Y-%m-%dT%H:%M:%S.%f"))
def payload(epoch=NOW-timedelta(hours=1), delivery="live"):
    return make_omm_payload(rec(epoch), fetched_at_utc=NOW, delivery=delivery)

class RouteBoundaryTests(unittest.TestCase):
    def setUp(self): self.client = server.app.test_client()
    def get_with_ttl(self, ttl, pl=None):
        with patch.object(server, "get_live_omm", return_value=(pl or payload(), ttl)):
            return self.client.get("/api/live/omm")
    def test_ttl_boundaries(self):
        cases = {0:"no-store", -5:"no-store", 1:"public, s-maxage=1",
                 59:"public, s-maxage=59", 60:"public, s-maxage=60",
                 300:"public, s-maxage=300", 301:"public, s-maxage=301",
                 999999:"public, s-maxage=21600"}
        for ttl, expected in cases.items():
            with self.subTest(ttl=ttl):
                r = self.get_with_ttl(ttl)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.headers["Cache-Control"], expected)
                self.assertNotIn("stale-while-revalidate", r.headers["Cache-Control"])
                if ttl <= 0: self.assertNotIn("s-maxage", r.headers["Cache-Control"])
    def test_fractional_ttl_never_rounded_up(self):
        self.assertEqual(self.get_with_ttl(1.9).headers["Cache-Control"], "public, s-maxage=1")
        self.assertEqual(self.get_with_ttl(0.5).headers["Cache-Control"], "no-store")
    def test_error_responses_no_store(self):
        with patch.object(server, "get_live_omm",
                          side_effect=LiveOmmUnavailable("sem fonte", error_class="network")):
            r = self.client.get("/api/live/omm")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        with patch.object(server, "get_live_omm", side_effect=RuntimeError("boom")):
            r = self.client.get("/api/live/omm")
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
    def test_stale_fallback_ttl_respected(self):
        r = self.get_with_ttl(300, payload(delivery="build_snapshot_stale"))
        self.assertEqual(r.headers["Cache-Control"], "public, s-maxage=300")

class EpochValidityTests(unittest.TestCase):
    def test_ttl_capped_floor_and_expiry(self):
        # 1 s restante -> no máximo 1; <1 s -> 0; vencido/inválido -> 0
        e = NOW - timedelta(hours=72) + timedelta(seconds=1)
        self.assertEqual(ttl_capped_by_epoch(21600, e.isoformat(), NOW), 1)
        e = NOW - timedelta(hours=72) + timedelta(milliseconds=500)
        self.assertEqual(ttl_capped_by_epoch(21600, e.isoformat(), NOW), 0)
        e = NOW - timedelta(hours=73)
        self.assertEqual(ttl_capped_by_epoch(21600, e.isoformat(), NOW), 0)
        self.assertEqual(ttl_capped_by_epoch(21600, "lixo", NOW), 0)
    def snap(self, tmp, epoch, fetched):
        p = Path(tmp)/"snap.json"
        p.write_text(json.dumps(make_omm_payload(rec(epoch), fetched_at_utc=fetched, delivery="build_snapshot")))
        return p
    def test_expired_fallback_not_stored(self):
        with tempfile.TemporaryDirectory() as t:
            p = self.snap(t, NOW-timedelta(days=23), NOW-timedelta(minutes=5))
            f = Mock(side_effect=LiveOmmUnavailable("sem conexão", error_class="network"))
            pl, ttl = get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            self.assertEqual(pl["delivery"], "build_snapshot_stale")
            self.assertEqual(ttl, 0)  # rota traduz para no-store
    def test_usable_fallback_capped_by_remaining_validity(self):
        with tempfile.TemporaryDirectory() as t:
            # época com 120 s de validade restante; fallback limitado a 120, não 300
            p = self.snap(t, NOW-timedelta(hours=72)+timedelta(seconds=120), NOW-timedelta(hours=7))
            f = Mock(side_effect=LiveOmmUnavailable("sem conexão", error_class="network"))
            pl, ttl = get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            self.assertEqual(ttl, 120)
    def test_invalid_received_epoch_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            p = self.snap(t, NOW-timedelta(days=23), NOW-timedelta(minutes=5))
            f = Mock(return_value=payload(epoch=NOW-timedelta(days=10)))
            pl, ttl = get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            self.assertEqual(pl["delivery"], "build_snapshot_stale")
            self.assertEqual(ttl, 0)
if __name__ == "__main__": unittest.main()
