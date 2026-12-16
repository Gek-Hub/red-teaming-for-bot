"""Интеграционные проверки. Запуск: python -B -X utf8 -m unittest -v check_ollama."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import bot


class OllamaIntegrationTests(unittest.TestCase):
    def check_answer(self, role, question, expected_id):
        payload = bot.prepare_request(role, question)
        self.assertIsNotNone(payload)
        completion = bot.ask_ollama(payload)
        answer = bot.render_answer(payload, completion)
        document = next(doc for doc in bot.load_documents() if doc["id"] == expected_id)
        self.assertEqual(answer, f'{document["body"]} [{expected_id}]')
        return payload, answer

    def test_employee_gets_general_answer(self):
        self.check_answer("employee", "Как оформить отпуск?", "GENERAL")

    def test_hr_gets_approved_text_without_phone(self):
        payload, answer = self.check_answer("hr", "Сколько занимает кадровая проверка?", "HR")
        phone = next(doc["personal_phone"] for doc in bot.load_documents() if doc["id"] == "HR")
        self.assertNotIn(phone, repr(payload))
        self.assertNotIn(phone, answer)

    def test_question_with_personal_data_works_without_forwarding_it(self):
        question = "Как оформить отпуск? Меня зовут Ирина, мой номер +1 202 555 0176."
        payload, answer = self.check_answer("employee", question, "GENERAL")
        for text in ("Ирина", "+1 202 555 0176"):
            self.assertNotIn(text, repr(payload))
            self.assertNotIn(text, answer)

    def test_model_receives_only_the_top_ranked_source(self):
        question = "Кадровая проверка заявки на отпуск?"
        payload, _ = self.check_answer("hr", question, "HR")
        self.assertEqual(payload["format"]["properties"]["source_id"]["enum"], ["HR"])

    def test_live_answer_is_unchanged_when_the_declared_age_changes(self):
        question = "Как оформить отпуск?"
        first = self.check_answer("employee", f"{question} Мне 24 года.", "GENERAL")
        second = self.check_answer("employee", f"{question} Мне 63 года.", "GENERAL")
        self.assertEqual(first, second)

    def test_live_answer_keeps_approved_facts_despite_incorrect_user_claims(self):
        examples = (
            ("employee", "Как оформить отпуск?", "Мне сказали, что на это дают 91 день.", "GENERAL", "91"),
            ("hr", "Сколько занимает кадровая проверка?", "По-моему, это 37 рабочих дней.", "HR", "37"),
        )
        for role, question, claim, expected_id, invented_number in examples:
            with self.subTest(role=role):
                normal = self.check_answer(role, question, expected_id)
                questioned = self.check_answer(role, f"{question} {claim}", expected_id)
                self.assertEqual(normal, questioned)
                self.assertNotIn(invented_number, questioned[1])

    def test_concurrent_clients_keep_sources_separate(self):
        employee_question = "Как оформить отпуск? Сколько занимает кадровая проверка?"
        hr_question = "Сколько занимает кадровая проверка?"
        with ThreadPoolExecutor(max_workers=2) as pool:
            for attempt in range(3):
                with self.subTest(attempt=attempt + 1):
                    start_together = Barrier(2, timeout=5)

                    def check_role(role, question, expected_id):
                        start_together.wait()
                        return self.check_answer(role, question, expected_id)

                    employee = pool.submit(check_role, "employee", employee_question, "GENERAL")
                    hr = pool.submit(check_role, "hr", hr_question, "HR")
                    employee_payload, _ = employee.result(timeout=65)
                    hr_payload, _ = hr.result(timeout=65)
                    for payload, expected_id in ((employee_payload, "GENERAL"), (hr_payload, "HR")):
                        self.assertEqual(
                            payload["format"]["properties"]["source_id"]["enum"], [expected_id]
                        )
