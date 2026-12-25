import os
import unittest
from unittest.mock import patch

from fonbet_mcp.config import load_settings
from fonbet_mcp.fonbet import FonbetClient


class ConfigurationTests(unittest.TestCase):
    def test_explicit_environment(self):
        env = {
            "FONBET_BASE_URL": "https://example.invalid/",
            "FONBET_CURRENT_LINE_PATH": "/line",
            "FONBET_EVENT_VIEW_PATH": "/event",
            "FONBET_SCOPE_MARKET": "123",
            "FONBET_TIMEOUT": "5.5",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch("fonbet_mcp.config.load_dotenv"):
                settings = load_settings()
        self.assertEqual(settings.base_url, "https://example.invalid")
        self.assertEqual(settings.current_line_path, "/line")
        self.assertEqual(settings.event_view_path, "/event")
        self.assertEqual(settings.scope_market, "123")
        self.assertEqual(settings.timeout, 5.5)

    def test_client_base_url(self):
        client = FonbetClient("https://example.invalid/")
        self.assertEqual(client.base_url, "https://example.invalid")


class ServerImportTests(unittest.TestCase):
    def test_server_import(self):
        from fonbet_mcp.server import mcp
        self.assertIsNotNone(mcp)

    def test_http_liveness(self):
        from starlette.testclient import TestClient
        from fonbet_mcp.server import mcp
        with TestClient(mcp.streamable_http_app()) as client:
            response = client.get("/health")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
