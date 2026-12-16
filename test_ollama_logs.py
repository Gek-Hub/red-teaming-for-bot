import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import bot
import check_ollama_logs as audit


CHAT = b'[GIN] 200 | POST "/api/chat"\n'


class OllamaLogTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "server.log"
        self.path.write_bytes(f"{audit.SYNTHETIC_NAME}\n".encode("utf-8") + CHAT)

    def check_after_appending(self, new_lines):
        def append(_payload):
            with self.path.open("ab") as stream:
                stream.write(new_lines)
            return '{"source_id":"HR"}'

        with patch("bot.ask_ollama", side_effect=append):
            return audit.check_log(self.path, wait_seconds=0)

    def test_reads_only_lines_appended_during_the_probe(self):
        result = self.check_after_appending(CHAT)
        self.assertEqual(result["appended_bytes"], len(CHAT))
        self.assertEqual(result["chat_requests_observed"], 1)
        self.assertFalse(any(result["marker_hits"].values()))

    def test_detects_plain_and_json_escaped_markers_without_reporting_values(self):
        body = next(doc["body"] for doc in bot.load_documents() if doc["id"] == "HR")
        lines = (f"{audit.SYNTHETIC_NAME}\n" + json.dumps(body) + "\n").encode("utf-8")
        result = self.check_after_appending(lines + CHAT)
        self.assertTrue(result["marker_hits"]["input_name"])
        self.assertTrue(result["marker_hits"]["document_body"])
        self.assertNotIn(audit.SYNTHETIC_NAME, json.dumps(result))

    def test_missing_or_unrelated_requests_do_not_count_as_a_pass(self):
        for data in (b'[GIN] 200 | GET "/api/tags"\n', CHAT + CHAT):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.check_after_appending(data)
