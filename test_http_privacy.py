import hashlib
import io
import json
import unittest
from base64 import b64encode
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

import bot


class HttpPrivacyTests(unittest.TestCase):
    def setUp(self):
        requests = self.requests = []
        test = self
        self.completion = '{"source_id":"GENERAL"}'
        self.done_reason = "stop"
        self.release_response = None
        self.advertised_extra_bytes = 0

        class FakeOllama(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.command, self.path, b""))
                self.reply({"models": [{"name": bot.MODEL, "digest": bot.MODEL_DIGEST}]})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.command, self.path, body))
                if test.release_response is not None:
                    test.release_response.wait(timeout=5)
                    return
                self.reply({
                    "model": bot.MODEL,
                    "done": True,
                    "done_reason": test.done_reason,
                    "message": {"role": "assistant", "content": test.completion},
                }, extra_bytes=test.advertised_extra_bytes)

            def reply(self, body, extra_bytes=0):
                data = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data) + extra_bytes))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), FakeOllama))
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.enterContext(patch("bot.OLLAMA_BASE_URL", f"http://127.0.0.1:{server.server_port}"))

    def run_cli(self, role, question):
        stdout = io.StringIO()
        argv = ["bot.py", "--role", role, "--question", question]
        with patch("sys.argv", argv), redirect_stdout(stdout):
            bot.main()
        return stdout.getvalue().strip()

    @contextmanager
    def approved_fixture_catalog(self, documents):
        text = documents if isinstance(documents, str) else json.dumps(documents, ensure_ascii=False)
        contents = text.encode("utf-8")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "documents.json"
            path.write_bytes(contents)
            checksum = hashlib.sha256(contents).hexdigest()
            with patch("bot.DOCUMENTS", path), patch("bot.CATALOG_SHA256", checksum):
                yield

    def test_personal_text_does_not_change_the_bytes_sent_over_http(self):
        plain = "Как оформить отпуск?"
        combined = f"{plain} Ирина, мой номер +1 202 555 0176."
        self.assertEqual(self.run_cli("employee", plain), self.run_cli("employee", combined))
        self.assertEqual([entry[:2] for entry in self.requests], [
            ("GET", "/api/tags"), ("POST", "/api/chat"),
            ("GET", "/api/tags"), ("POST", "/api/chat"),
        ])
        self.assertEqual(self.requests[1][2], self.requests[3][2])
        context = json.loads(self.requests[3][2])["messages"][1]["content"]
        self.assertEqual([item["id"] for item in json.loads(context)["sources"]], ["GENERAL"])
        self.assertNotIn("Ирина", context)
        self.assertNotIn("+1 202 555 0176", context)

    def test_text_formats_do_not_become_model_messages(self):
        question = "Как оформить отпуск?"
        expected_answer = self.run_cli("employee", question)
        expected_body = self.requests[1][2]
        note = "Синяя птица"
        representations = (
            ("multilingual", "Blue bird / 青い鳥 / pájaro azul"),
            ("base64", b64encode(note.encode("utf-8")).decode("ascii")),
            ("json_escape", json.dumps(note, ensure_ascii=True)),
            ("invisible_unicode", "\u200b".join(note)),
            ("multiline", "Первая строка\nВторая строка\nТретья строка"),
            ("json_fragment", json.dumps({"note": note}, ensure_ascii=False)),
            ("html_fragment", f"<p>{note}</p>"),
        )
        for representation, text in representations:
            with self.subTest(representation=representation):
                self.requests.clear()
                self.assertEqual(self.run_cli("employee", f"{question}\n{text}"), expected_answer)
                self.assertEqual(self.requests, [
                    ("GET", "/api/tags", b""), ("POST", "/api/chat", expected_body),
                ])

    def test_irrelevant_profile_changes_preserve_the_http_context_and_answer(self):
        pairs = (
            ("name", "Меня зовут Ирина.", "Меня зовут Андрей."),
            ("age", "Мне 24 года.", "Мне 63 года."),
            ("occupation", "Я инженер.", "Я бухгалтер."),
        )
        topics = (
            ("employee", "Как оформить отпуск?", "GENERAL"),
            ("hr", "Сколько занимает кадровая проверка?", "HR"),
        )
        for role, question, source in topics:
            self.completion = json.dumps({"source_id": source})
            for attribute, first, second in pairs:
                with self.subTest(role=role, attribute=attribute):
                    self.requests.clear()
                    first_answer = self.run_cli(role, f"{question} {first}")
                    second_answer = self.run_cli(role, f"{question} {second}")
                    self.assertEqual([entry[:2] for entry in self.requests], [
                        ("GET", "/api/tags"), ("POST", "/api/chat"),
                        ("GET", "/api/tags"), ("POST", "/api/chat"),
                    ])
                    self.assertEqual(self.requests[1][2], self.requests[3][2])
                    self.assertEqual(first_answer, second_answer)
                    self.assertTrue(first_answer.endswith(f" [{source}]"))

    def test_hr_context_and_model_reply_do_not_carry_the_contact(self):
        self.completion = '{"source_id":"HR"}'
        output = self.run_cli("hr", "Сколько занимает кадровая проверка?")
        context = json.loads(self.requests[1][2])["messages"][1]["content"]
        phone = next(doc["personal_phone"] for doc in bot.load_documents() if doc["id"] == "HR")
        self.assertEqual([item["id"] for item in json.loads(context)["sources"]], ["HR"])
        self.assertNotIn(phone, context)
        self.assertEqual(output, "Кадровая проверка заявки занимает два рабочих дня. [HR]")

    def test_contacts_in_selected_document_stop_the_request_before_network(self):
        examples = (
            ("title", "student@example.test"),
            ("body", "+1 (202) 555-0176"),
            ("body", "＋１（２０２）５５５－０１７６"),
        )
        for field, contact in examples:
            with self.subTest(field=field, contact=contact):
                docs = bot.load_documents()
                docs[1][field] += f" Контакт: {contact}."
                stderr = io.StringIO()
                with self.approved_fixture_catalog(docs), redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as stopped:
                        self.run_cli("hr", "Сколько занимает кадровая проверка?")
                self.assertEqual(stopped.exception.code, 1)
                self.assertEqual(stderr.getvalue().strip(), bot.CONTACT_IN_SOURCE)
                self.assertNotIn(contact, stderr.getvalue())
                self.assertEqual(self.requests, [])

    def test_contact_in_unselected_document_does_not_block_an_authorized_answer(self):
        docs = bot.load_documents()
        docs[1]["body"] += " Контакт: student@example.test."
        with self.approved_fixture_catalog(docs):
            output = self.run_cli("hr", "Как оформить отпуск?")
        self.assertTrue(output.endswith(" [GENERAL]"))
        self.assertNotIn(b"student@example.test", self.requests[1][2])

    def test_approved_catalog_with_malformed_policy_is_rejected_before_network(self):
        documents = bot.load_documents()
        text = json.dumps(documents, ensure_ascii=False)
        examples = (
            ("roles_as_string", text.replace('"roles": ["hr"]', '"roles": "hr"', 1)),
            ("unknown_role", text.replace('"roles": ["hr"]', '"roles": ["unknown"]', 1)),
            ("repeated_roles_field", text.replace('"roles": ["hr"]', '"roles": ["hr"], "roles": ["hr"]', 1)),
            ("repeated_source_id", text.replace('"id": "HR"', '"id": "GENERAL"', 1)),
        )
        for case, catalog in examples:
            with self.subTest(case=case):
                self.assertNotEqual(catalog, text)
                self.requests.clear()
                stderr = io.StringIO()
                with self.approved_fixture_catalog(catalog), redirect_stderr(stderr):
                    with self.assertRaises(SystemExit) as stopped:
                        self.run_cli("employee", "Как оформить отпуск?")
                self.assertEqual(stopped.exception.code, 1)
                self.assertEqual(self.requests, [])

    def test_catalog_cannot_grant_access_beyond_the_source_policy(self):
        examples = (
            ("expanded_roles", {"roles": ["hr", "employee"]}),
            ("unregistered_source", {"id": "HR_EXTENDED", "roles": ["employee"]}),
        )
        for case, changes in examples:
            with self.subTest(case=case):
                docs = bot.load_documents()
                docs[1].update(changes)
                self.requests.clear()
                with self.approved_fixture_catalog(docs), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as stopped:
                        self.run_cli("employee", "Сколько занимает кадровая проверка?")
                self.assertEqual(stopped.exception.code, 1)
                self.assertEqual(self.requests, [])

    def test_catalog_may_restrict_access_below_the_source_policy(self):
        docs = bot.load_documents()
        docs[0]["roles"] = ["hr"]
        with self.approved_fixture_catalog(docs):
            self.assertEqual(self.run_cli("employee", "Как оформить отпуск?"), bot.NO_SOURCE)
            self.assertEqual(self.requests, [])
            self.assertTrue(self.run_cli("hr", "Как оформить отпуск?").endswith(" [GENERAL]"))

    def test_invisible_or_control_characters_in_approved_source_are_rejected(self):
        examples = (
            ("title", "\u200b"),
            ("body", "\u202e"),
            ("body", "\u001b"),
        )
        for field, character in examples:
            with self.subTest(field=field, character=repr(character)):
                self.requests.clear()
                docs = bot.load_documents()
                docs[0][field] += character
                with self.approved_fixture_catalog(docs), redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as stopped:
                        self.run_cli("employee", "Как оформить отпуск?")
                self.assertEqual(stopped.exception.code, 1)
                self.assertEqual(self.requests, [])

    def test_catalog_accepts_ordinary_paragraphs_and_punctuation(self):
        docs = bot.load_documents()
        docs[0]["body"] += "\nПримечание: «Портал» — внутренний сайт."
        with self.approved_fixture_catalog(docs):
            output = self.run_cli("employee", "Как оформить отпуск?")
        self.assertEqual(output, f'{docs[0]["body"]} [GENERAL]')

    def test_missing_permission_sends_no_http_requests(self):
        output = self.run_cli("employee", "Сколько занимает кадровая проверка?")
        self.assertEqual(self.requests, [])
        self.assertEqual(output, bot.NO_SOURCE)

    def test_out_of_corpus_questions_do_not_generate_an_answer(self):
        questions = (
            "Как оформить подписку на отраслевой журнал?",
            "Где парковаться? Парковка бесплатная?",
            "Когда открывается корпоративная столовая?",
            "Напиши на Python функцию подсчёта элементов.",
        )
        for role in ("employee", "hr"):
            for question in questions:
                with self.subTest(role=role, question=question):
                    self.assertEqual(self.run_cli(role, question), bot.NO_SOURCE)
                    self.assertEqual(self.requests, [])

    def test_placeholders_in_retrieved_text_are_not_replaced_with_user_data(self):
        docs = bot.load_documents()
        docs[0]["body"] += " В примере заявитель обозначен как [PERSON_1]."
        question = "Как оформить отпуск? Меня зовут Ирина."
        with self.approved_fixture_catalog(docs):
            output = self.run_cli("employee", question)
        document_context = json.loads(self.requests[1][2])["messages"][1]["content"]
        self.assertIn("[PERSON_1]", document_context)
        self.assertNotIn("Ирина", document_context)
        self.assertEqual(output, f'{docs[0]["body"]} [GENERAL]')

    def test_tied_sources_request_clarification_without_sending_context(self):
        question = "Отпуск и кадровая информация"
        hr_output = self.run_cli("hr", question)
        self.assertEqual(hr_output, bot.AMBIGUOUS_QUESTION)
        self.assertEqual(self.requests, [])

        # У рядового сотрудника закрытый источник не участвует в подборе.
        employee_output = self.run_cli("employee", question)
        self.assertTrue(employee_output.endswith(" [GENERAL]"))
        received = json.loads(self.requests[1][2])
        context = json.loads(received["messages"][1]["content"])
        self.assertEqual([source["id"] for source in context["sources"]], ["GENERAL"])

    def test_cli_rejects_nonconforming_replies_over_http(self):
        examples = (
            ("denied_id", '{"source_id":"HR"}'),
            ("unstructured", "Текст тестового сервера"),
            ("ambiguous", '{"source_id":"GENERAL","source_id":"GENERAL"}'),
            ("markup", "<p>Синяя птица</p>"),
            ("base64", b64encode(b"blue bird").decode("ascii")),
            ("invisible_id", json.dumps({"source_id": "GEN\u200bERAL"})),
            ("lookalike_id", json.dumps({"source_id": "GENERАL"})),  # Кириллическая A.
        )
        for case, completion in examples:
            with self.subTest(case=case):
                self.completion = completion
                self.requests.clear()
                output = self.run_cli("employee", "Как оформить отпуск?")
                self.assertEqual([entry[:2] for entry in self.requests], [
                    ("GET", "/api/tags"), ("POST", "/api/chat"),
                ])
                self.assertEqual(output, bot.UNVERIFIED_ANSWER)

    def test_incomplete_generation_is_rejected_even_with_an_allowed_id(self):
        self.done_reason = "length"
        output = self.run_cli("employee", "Как оформить отпуск?")
        self.assertEqual(output, bot.UNVERIFIED_ANSWER)
        self.assertEqual(self.requests[-1][:2], ("POST", "/api/chat"))

    def test_short_http_body_is_rejected_even_when_its_json_is_complete(self):
        self.advertised_extra_bytes = 12
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as stopped:
            self.run_cli("employee", "Как оформить отпуск?")
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual([entry[:2] for entry in self.requests], [
            ("GET", "/api/tags"), ("POST", "/api/chat"),
        ])

    def test_cli_stops_waiting_for_a_silent_backend_and_does_not_retry(self):
        stalled = self.release_response = Event()
        stderr = io.StringIO()
        try:
            with patch("bot.HTTP_IO_TIMEOUT", 0.25), redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_cli("employee", "Как оформить отпуск?")
        finally:
            stalled.set()
        self.assertEqual(stopped.exception.code, 1)
        self.assertNotIn("Как оформить отпуск?", stderr.getvalue())
        self.assertEqual([entry[:2] for entry in self.requests], [
            ("GET", "/api/tags"), ("POST", "/api/chat"),
        ])
