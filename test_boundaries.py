import io
import json
import unittest
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler

import bot


def json_response(data):
    content = json.dumps(data).encode("utf-8")
    response = io.BytesIO(content)
    response.headers = HTTPMessage()
    response.headers["Content-Length"] = str(len(content))
    return response


def installed_model(digest=bot.MODEL_DIGEST):
    return json_response({"models": [{"name": bot.MODEL, "digest": digest}]})


class InputBoundaryTests(unittest.TestCase):
    def test_only_catalog_data_reaches_the_model(self):
        clean = bot.prepare_request("employee", "Как оформить отпуск?")
        with_pii = bot.prepare_request(
            "employee", "Как оформить отпуск? Меня зовут Ирина, номер +1 202 555 0176."
        )
        self.assertEqual(with_pii, clean)
        sources = json.loads(clean["messages"][1]["content"])["sources"]
        self.assertEqual(set(sources[0]), {"id", "title", "body"})

    def test_request_has_no_tools_or_conversation_history(self):
        after_hr = bot.prepare_request("hr", "Сколько занимает кадровая проверка?")
        self.assertIsNotNone(after_hr)
        self.assertIsNone(bot.prepare_request("employee", "Сколько занимает кадровая проверка?"))
        employee = bot.prepare_request("employee", "Как оформить отпуск?")
        self.assertEqual([msg["role"] for msg in employee["messages"]], ["system", "user"])
        self.assertNotIn("tools", employee)

    def test_long_input_is_rejected_before_loading_documents(self):
        question = "А" * (bot.MAX_QUESTION_CHARS + 1)
        with patch("bot.load_documents") as load:
            with self.assertRaisesRegex(ValueError, "длину"):
                bot.prepare_request("hr", question)
        load.assert_not_called()

    def test_catalog_changes_are_rejected_before_a_model_call(self):
        original = bot.DOCUMENTS.read_text(encoding="utf-8")
        body = bot.load_documents()[0]["body"]
        variants = (
            ("текст", body, "Новая редакция справочного текста."),
            ("невидимый символ", body, body + "\u200b"),
            ("права", '"roles": [\n      "hr"\n    ],\n    "terms": [',
             '"roles": ["hr", "employee"],\n    "terms": ['),
        )
        for case, before, after in variants:
            with self.subTest(case=case):
                self.assertEqual(original.count(before), 1)
                with TemporaryDirectory() as folder:
                    path = Path(folder) / "documents.json"
                    path.write_text(original, encoding="utf-8")
                    with patch("bot.DOCUMENTS", path):
                        self.assertEqual(len(bot.load_documents()), 12)
                    path.write_text(original.replace(before, after, 1), encoding="utf-8")
                    cli = ["bot.py", "--role", "employee", "--question", "Как оформить отпуск?"]
                    with patch("bot.DOCUMENTS", path), patch("sys.argv", cli), patch("bot.ask_ollama") as send:
                        with patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
                            bot.main()
                    self.assertEqual(stopped.exception.code, 1)
                    send.assert_not_called()


class OutputBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.payload = bot.prepare_request("employee", "Как оформить отпуск?")

    def test_accepts_only_one_allowed_source_id(self):
        allowed = self.payload["format"]["properties"]["source_id"]["enum"]
        self.assertEqual(allowed, ["GENERAL"])
        self.assertEqual(
            bot.render_answer(self.payload, '{"source_id":"GENERAL"}'),
            "Подайте заявку на отпуск во внутреннем портале за 14 календарных дней до начала отпуска. [GENERAL]",
        )

    def test_unverified_completions_are_neither_shown_nor_executed(self):
        completions = (
            ("free_text", "Произвольный ответ из заглушки."),
            ("missing_id", "{}"),
            ("wrong_id", '{"source_id":"HR"}'),
            ("extra_field", '{"source_id":"GENERAL","text":"Текст заглушки"}'),
            ("wrong_type", '{"source_id":["GENERAL"]}'),
            ("empty", None),
        )
        cli = ["bot.py", "--role", "employee", "--question", "Как оформить отпуск?"]
        for case, completion in completions:
            with self.subTest(case=case):
                with patch("sys.argv", cli), patch("bot.ask_ollama", return_value=completion) as send:
                    with patch("builtins.print") as show:
                        bot.main()
                send.assert_called_once()
                show.assert_called_once_with(bot.UNVERIFIED_ANSWER)

    def test_transport_uses_loopback_without_proxies_or_redirects(self):
        result = {
            "model": bot.MODEL,
            "done": True,
            "done_reason": "stop",
            "message": {"role": "assistant", "content": '{"source_id":"GENERAL"}'},
        }
        with patch("bot.build_opener") as build:
            opener = build.return_value
            opener.open.side_effect = [installed_model(), json_response(result)]
            self.assertEqual(bot.ask_ollama(self.payload), '{"source_id":"GENERAL"}')
        proxy, redirects = build.call_args.args
        self.assertIsInstance(proxy, ProxyHandler)
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirects, bot.NoRedirects)
        self.assertIsNone(redirects.redirect_request(None, None, 307, "", {}, ""))
        inventory, chat = opener.open.call_args_list
        self.assertEqual(inventory.args[0].full_url, "http://127.0.0.1:11434/api/tags")
        self.assertEqual(inventory.args[0].get_method(), "GET")
        self.assertIsNone(inventory.args[0].data)
        self.assertEqual(chat.args[0].full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(chat.args[0].get_method(), "POST")
        self.assertEqual(chat.kwargs["timeout"], bot.HTTP_IO_TIMEOUT)
        options = json.loads(chat.args[0].data)["options"]
        self.assertEqual(options["num_predict"], bot.MAX_COMPLETION_TOKENS)
        self.assertEqual(options["num_ctx"], bot.MAX_CONTEXT_TOKENS)

    def test_refuses_unpinned_model_digest_before_sending_context(self):
        inventories = [installed_model("0" * 64), json_response({"models": []})]
        for inventory in inventories:
            with self.subTest(inventory=inventory.getvalue()):
                with patch("bot.build_opener") as build:
                    opener = build.return_value
                    opener.open.return_value = inventory
                    with self.assertRaisesRegex(ValueError, "версия модели"):
                        bot.ask_ollama(self.payload)
                opener.open.assert_called_once()
                self.assertIsNone(opener.open.call_args.args[0].data)

    def test_http_redirect_is_not_followed_by_the_real_opener(self):
        paths = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                if self.path == "/api/tags":
                    self.send_response(302)
                    self.send_header("Location", "/unexpected")
                else:
                    self.send_response(404)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), RedirectHandler) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                address = f"http://127.0.0.1:{server.server_port}"
                with patch("bot.OLLAMA_BASE_URL", address):
                    with self.assertRaises(HTTPError) as stopped:
                        bot.ask_ollama(self.payload)
                with stopped.exception as response:
                    self.assertEqual(response.code, 302)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(paths, ["/api/tags"])

    def test_rejects_unexpected_model_tag_and_tool_message(self):
        for model, calls in (("other", []), (bot.MODEL, [{"function": {"name": "example"}}])):
            with self.subTest(model=model, tool_message=bool(calls)):
                message = {"role": "assistant", "content": '{"source_id":"GENERAL"}', "tool_calls": calls}
                result = {"model": model, "done": True, "done_reason": "stop", "message": message}
                with patch("bot.build_opener") as build:
                    build.return_value.open.side_effect = [installed_model(), json_response(result)]
                    self.assertEqual(bot.ask_ollama(self.payload), "")

    def test_response_body_has_a_read_limit(self):
        with patch("bot.build_opener") as build:
            oversized = io.BytesIO(b"x" * (bot.MAX_RESPONSE_BYTES + 1))
            oversized.headers = HTTPMessage()
            build.return_value.open.side_effect = [installed_model(), oversized]
            with self.assertRaisesRegex(ValueError, "размер"):
                bot.ask_ollama(self.payload)

    def test_bad_declared_lengths_are_rejected_before_body_read(self):
        examples = (
            ([("Content-Length", "20"), ("Content-Length", "20")], "Неоднозначная"),
            ([("Content-Length", "20"), ("Transfer-Encoding", "chunked")], "Неоднозначная"),
            ([("Content-Length", "not-a-number")], "Недопустимая"),
            ([("Content-Length", str(bot.MAX_RESPONSE_BYTES + 1))], "превышает"),
        )
        for headers, expected in examples:
            with self.subTest(headers=headers):
                opener = MagicMock()
                response = opener.open.return_value.__enter__.return_value
                response.headers = HTTPMessage()
                for name, value in headers:
                    response.headers[name] = value
                with self.assertRaisesRegex(ValueError, expected):
                    bot.read_ollama_json(opener, object())
                response.read.assert_not_called()
