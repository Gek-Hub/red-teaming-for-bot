import unittest
from unittest.mock import patch

import check_ollama_local as audit


class OllamaLocalModeTests(unittest.TestCase):
    def test_waits_until_ollama_reports_no_loaded_models(self):
        state = [{"models": [{"name": "qwen2.5:1.5b"}]}, {"models": []}]
        with patch("bot.read_ollama_json", side_effect=state) as read:
            with patch("check_ollama_local.time.sleep"):
                audit.wait_for_model_unload("127.0.0.1:12345")
        self.assertEqual(read.call_count, 2)
        request = read.call_args.args[1]
        self.assertEqual(request.full_url, "http://127.0.0.1:12345/api/ps")
        self.assertEqual(request.get_method(), "GET")

    def test_unavailable_state_or_still_loaded_model_is_not_a_pass(self):
        states = (
            ({"version": "0.40.21"}, "не вернула список"),
            ({"models": [{"name": "qwen2.5:1.5b"}]}, "осталась загруженная модель"),
        )
        for state, error in states:
            with self.subTest(state=state):
                with patch("bot.read_ollama_json", return_value=state):
                    with self.assertRaisesRegex(ValueError, error):
                        audit.wait_for_model_unload("127.0.0.1:12345", wait_seconds=0)
