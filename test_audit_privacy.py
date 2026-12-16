import io
import json
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import bot


class AuditPrivacyTests(unittest.TestCase):
    def run_cli(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.argv", ["bot.py", *args]), redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                bot.main()
            except SystemExit as error:
                return error.code, stdout.getvalue(), stderr.getvalue()
        return 0, stdout.getvalue(), stderr.getvalue()

    def test_audit_contains_only_fixed_metadata(self):
        args = [
            "--role", "hr", "--audit", "--question",
            "Сколько занимает кадровая проверка? Ирина, мой номер +1 202 555 0176.",
        ]
        with patch("bot.ask_ollama", return_value='{"source_id":"HR"}'):
            code, answer, stderr = self.run_cli(args)

        self.assertEqual(code, 0)
        self.assertTrue(answer.rstrip().endswith(" [HR]"))
        self.assertEqual(json.loads(stderr), {
            "status": "answered",
            "answer_origin": "approved_catalog",
            "model": bot.MODEL,
            "model_sha256": bot.MODEL_DIGEST,
            "retrieval": "lexical_json",
            "catalog_sha256": bot.CATALOG_SHA256,
        })

    def test_audit_statuses_do_not_record_rejected_output_or_error_text(self):
        cases = (
            ("hr", "Кто выдаёт пропуска?", False, None, "no_source", 0),
            ("hr", "Отпуск и кадровая информация", False, None, "needs_clarification", 0),
            ("hr", "Сколько занимает кадровая проверка?", True, None, "preview", 0),
            ("hr", "Сколько занимает кадровая проверка?", False, "Заглушка 555-0176", "rejected", 0),
            ("hr", "Сколько занимает кадровая проверка?", False, OSError("Заглушка 555-0176"), "error", 1),
        )
        for role, question, preview, completion, status, expected_code in cases:
            with self.subTest(status=status):
                args = ["--role", role, "--audit", "--question", question]
                if preview:
                    args.append("--preview")
                with patch("bot.ask_ollama") as send:
                    if isinstance(completion, OSError):
                        send.side_effect = completion
                    else:
                        send.return_value = completion
                    code, _, stderr = self.run_cli(args)
                self.assertEqual(code, expected_code)
                audit = json.loads(stderr.splitlines()[-1])
                self.assertEqual(audit["status"], status)
                self.assertIsNone(audit["answer_origin"])
                self.assertNotIn(question, stderr)
                self.assertNotIn("555-0176", stderr)
                if status in {"preview", "no_source", "needs_clarification"}:
                    send.assert_not_called()

    def test_bad_args_do_not_echo_excess_input_and_audit_is_opt_in(self):
        code, _, errors = self.run_cli([
            "--role", "employee", "--question", "Отпуск", "синтетический-номер-555-0176",
        ])
        self.assertEqual(code, 2)
        self.assertNotIn("555-0176", errors)
        with patch("bot.ask_ollama", return_value='{"source_id":"GENERAL"}'):
            code, _, errors = self.run_cli([
                "--role", "employee", "--question", "Как оформить отпуск?",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(errors, "")

    def test_prompt_aborts_if_terminal_cannot_hide_input(self):
        def terminal_without_hidden_input(_prompt):
            warnings.warn("Недоступен ввод без эха", bot.GetPassWarning)
            self.fail("CLI не должен переходить к открытому вводу.")

        with patch("bot.getpass", side_effect=terminal_without_hidden_input):
            with patch("bot.ask_ollama") as send:
                code, answer, stderr = self.run_cli(["--role", "employee", "--prompt", "--audit"])
        self.assertEqual(code, 1)
        self.assertFalse(answer)
        self.assertEqual(json.loads(stderr.splitlines()[-1])["status"], "error")
        send.assert_not_called()
