import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from chatroom.config import Config
from chatroom.tools import execute


class WebSearchTests(unittest.TestCase):
    def test_search_returns_citable_sources(self):
        payload = {"output": [{"type": "message", "content": [{
            "type": "output_text", "text": "Research update.",
            "annotations": [
                {"type": "url_citation", "title": "Quarterly results",
                 "url": "https://example.org/report", "content": "Financial results."},
                {"type": "url_citation", "title": "Skip", "url": "javascript:alert(1)"},
            ],
        }]}]}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "dummy-key"}):
            with patch("chatroom.tools.urlopen", return_value=io.BytesIO(json.dumps(payload).encode())) as fetch:
                result = execute(None, "analyst", ("web_search",), "web_search",
                                 {"query": "quarterly results"})
        request = fetch.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.get_header("Authorization"), "Bearer dummy-key")
        self.assertEqual(body["input"], "quarterly results")
        self.assertEqual(body["model"], "openai/gpt-4.1-nano")
        self.assertEqual(body["tools"][0]["parameters"]["max_uses"], 1)
        self.assertEqual(json.loads(result), {
            "summary": "Research update.",
            "sources": [{"title": "Quarterly results", "url": "https://example.org/report",
                         "snippet": "Financial results."}],
        })

    def test_search_stays_unavailable_without_a_key(self):
        path = Path(__file__).resolve().parents[1] / "room.toml"
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": ""}):
            config = Config(path)
        self.assertEqual(config.max_messages, 40)
        self.assertFalse(config.web_search_available)
        self.assertTrue(all("web_search" not in agent.tools for agent in config.agents))
