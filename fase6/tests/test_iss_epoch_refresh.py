from __future__ import annotations
import json, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.celestrak import TransferGate
from scripts.live_orbit import LiveOmmUnavailable, epoch_is_usable, fetch_live_omm, get_live_omm, make_omm_payload
FIXTURE = json.loads((ROOT/"tests"/"fixtures"/"iss_omm_sample.json").read_text())
RECORD = FIXTURE["elements"]
NOW = datetime(2026,12,11,12,0,tzinfo=timezone.utc)
def rec(epoch): return dict(RECORD, EPOCH=epoch.strftime("%Y-%m-%dT%H:%M:%S"))
def snap(tmp, epoch, fetched):
    p = Path(tmp)/"snap.json"
    p.write_text(json.dumps(make_omm_payload(rec(epoch), fetched_at_utc=fetched, delivery="build_snapshot")))
    return p
def ok_fetcher(epoch=NOW-timedelta(hours=1)):
    return Mock(return_value=make_omm_payload(rec(epoch), fetched_at_utc=NOW, delivery="live"))
class EpochRefreshTests(unittest.TestCase):
    def test_recent_and_under72_usable_over72_blocked(self):
        self.assertTrue(epoch_is_usable((NOW-timedelta(hours=1)).isoformat(), NOW))
        self.assertTrue(epoch_is_usable((NOW-timedelta(hours=71)).isoformat(), NOW))
        self.assertFalse(epoch_is_usable((NOW-timedelta(hours=73)).isoformat(), NOW))
        self.assertFalse(epoch_is_usable((NOW+timedelta(days=2)).isoformat(), NOW))
        self.assertFalse(epoch_is_usable("lixo", NOW))
    def test_old_snapshot_success_replaces(self):
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(days=23), NOW-timedelta(minutes=5))  # recarimbado
            f=ok_fetcher(); payload,ttl=get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            f.assert_called_once(); self.assertEqual(payload["delivery"],"live")
    def test_old_snapshot_failure_stale_short_ttl(self):
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(days=23), NOW-timedelta(minutes=5))
            f=Mock(side_effect=LiveOmmUnavailable("sem conexão", error_class="network"))
            payload,ttl=get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            self.assertEqual(payload["delivery"],"build_snapshot_stale"); self.assertLessEqual(ttl,300); self.assertIn("warning",payload)
    def test_fresh_snapshot_no_transfer_cache(self):
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(hours=2), NOW-timedelta(minutes=30))
            f=ok_fetcher(); payload,ttl=get_live_omm(p, now=NOW, fetcher=f, gate=TransferGate())
            f.assert_not_called(); self.assertEqual(payload["epoch_utc"][:13], (NOW-timedelta(hours=2)).strftime("%Y-%m-%dT%H"))
    def test_metadata_preserved(self):
        payload=make_omm_payload(rec(NOW-timedelta(hours=3)), fetched_at_utc=NOW)
        self.assertTrue(payload["fetched_at_utc"].startswith("2026-12-11T12:00"))
        self.assertTrue(payload["epoch_utc"].startswith("2026-12-11T09:00"))
    def test_invalid_empty_timeout_connection_rejected(self):
        # fetch_live_omm com opener mockado via celestrak: época antiga em HTTP 200 é rejeitada
        import scripts.live_orbit as lo
        orig=lo.fetch_omm_csv
        try:
            for body,err in [([rec(NOW-timedelta(days=10))],None), ([],None)]:
                lo.fetch_omm_csv=lambda *a,**k: body
                with self.assertRaises(LiveOmmUnavailable): fetch_live_omm(now=NOW, gate=TransferGate())
            from scripts.live_orbit import CelestrakError
            for cls in ("timeout","network"):
                def boom(*a,**k): raise CelestrakError(cls, "falha")
                lo.fetch_omm_csv=boom
                with self.assertRaises(LiveOmmUnavailable): fetch_live_omm(now=NOW, gate=TransferGate())
        finally: lo.fetch_omm_csv=orig
    def test_button_rereads_endpoint(self):
        js=(ROOT/"web"/"assets"/"live-orbit.js").read_text()
        self.assertIn("/api/live/omm", js); self.assertIn("Atualizar", (ROOT/"web"/"index.html").read_text() if (ROOT/"web"/"index.html").exists() else js)
if __name__=="__main__": unittest.main()

class Audit33Tests(unittest.TestCase):
    def test_ttl_capped_by_epoch_remaining(self):
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(hours=71,minutes=59), NOW)
            payload,ttl=get_live_omm(p, now=NOW, fetcher=ok_fetcher(), gate=TransferGate())
            self.assertLessEqual(ttl, 120)
    def test_future_tolerance_300s(self):
        self.assertTrue(epoch_is_usable((NOW+timedelta(minutes=4)).isoformat(), NOW))
        self.assertFalse(epoch_is_usable((NOW+timedelta(minutes=6)).isoformat(), NOW))
    def test_fetcher_old_epoch_rejected_and_no_regression(self):
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(days=23), NOW-timedelta(days=23))
            bad=Mock(return_value=make_omm_payload(rec(NOW-timedelta(days=10)), fetched_at_utc=NOW, delivery="live"))
            payload,ttl=get_live_omm(p, now=NOW, fetcher=bad, gate=TransferGate())
            self.assertEqual(payload["delivery"],"build_snapshot_stale"); self.assertLessEqual(ttl,300)
        with tempfile.TemporaryDirectory() as t:
            p=snap(t, NOW-timedelta(hours=1), NOW-timedelta(hours=7))
            older=Mock(return_value=make_omm_payload(rec(NOW-timedelta(hours=71)), fetched_at_utc=NOW, delivery="live"))
            payload,ttl=get_live_omm(p, now=NOW, fetcher=older, gate=TransferGate())
            self.assertTrue(payload["epoch_utc"].startswith((NOW-timedelta(hours=1)).strftime("%Y-%m-%dT%H")))
