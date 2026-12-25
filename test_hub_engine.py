"""Unit and API tests for BIST Radar Hub auth, watchlist, calendar, and movement alerts."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import hub_engine
from server import app


class HubEngineTests(unittest.TestCase):
    def test_password_verification(self):
        self.assertTrue(hub_engine.verify_password("DependencyAtlas111."))
        self.assertFalse(hub_engine.verify_password("wrong"))
        self.assertFalse(hub_engine.verify_password(""))

    def test_symbol_normalization_and_watchlist_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "hub_state.json"
            res = hub_engine.add_watchlist_symbol("bist", "sasa", path=state_path)
            self.assertEqual(res["symbol"], "SASA.IS")
            res_coin = hub_engine.add_watchlist_symbol("coin", "doge", path=state_path)
            self.assertEqual(res_coin["symbol"], "DOGE-USD")
            hub_engine.remove_watchlist_symbol("bist", "SASA.IS", path=state_path)
            st = hub_engine.load_state(state_path)
            self.assertNotIn("SASA.IS", st["watchlist"]["bist"])
            self.assertIn("DOGE-USD", st["watchlist"]["coin"])

    def test_calendar_and_movement_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "hub_state.json"
            ev = hub_engine.add_calendar_event(
                date_str="2026-12-30",
                symbol="NVDA",
                market="nasdaq",
                title="Bilanço takibi",
                importance="high",
                path=state_path,
            )
            self.assertEqual(ev["symbol"], "NVDA")

            def fake_fetcher(symbols):
                quotes = {
                    "NVDA": {"symbol": "NVDA", "price": 145.5, "prev_close": 138.0, "change_pct": 5.43, "volume": 1000},
                    "THYAO.IS": {"symbol": "THYAO.IS", "price": 310.0, "prev_close": 312.0, "change_pct": -0.64, "volume": 500},
                }
                news = [{"symbol": "NVDA", "title": "NVIDIA earnings preview", "published_at": "2026-12-25", "link": ""}]
                return quotes, news, None

            snap = hub_engine.get_hub_snapshot(force_refresh=True, fetcher=fake_fetcher, path=state_path)
            self.assertEqual(snap["stats"]["alerts_count"], 1)
            self.assertEqual(snap["movement_alerts"][0]["symbol"], "NVDA")
            self.assertEqual(len(snap["news"]), 1)
            self.assertTrue(hub_engine.delete_calendar_event(ev["id"], path=state_path))

    def test_hub_api_requires_password_login(self):
        client = app.test_client()
        self.assertEqual(client.get("/api/hub/snapshot").status_code, 401)
        self.assertEqual(client.post("/api/auth/login", json={"password": "bad"}).status_code, 401)
        self.assertEqual(client.post("/api/auth/login", json={"password": "DependencyAtlas111."}).status_code, 200)
        snap_resp = client.get("/api/hub/snapshot")
        self.assertEqual(snap_resp.status_code, 200)
        data = snap_resp.get_json()
        self.assertIn("stats", data)
        self.assertIn("watchlist", data)
        self.assertEqual(client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(client.get("/api/hub/snapshot").status_code, 401)


if __name__ == "__main__":
    unittest.main()
