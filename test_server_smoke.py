"""Smoke tests verifying bist-radar Flask app boots and serves core endpoints."""
from __future__ import annotations

import unittest

from server import app


class ServerSmokeTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_index_and_static_assets_serve_200(self):
        for path in ("/", "/app.js", "/styles.css"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"{path} returned {resp.status_code}")

    def test_api_health_returns_ok(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIsInstance(data, dict)
        self.assertIn("status", data)

    def test_api_notifications_returns_json(self):
        resp = self.client.get("/api/notifications")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertIsInstance(data, dict)
        self.assertIn("notifications", data)


if __name__ == "__main__":
    unittest.main()
