import json
import unittest
from unittest.mock import patch

from bot import NO_SOURCE, load_documents, main, prepare_request, render_answer


# В исходном инвентаре есть только подписи полей и ID учебных документов.
# «До» сравнивает набор данных на входе мер защиты с ожидаемым контрактом.
CASES = (
    # ID, роль, обычный вопрос, ожидаемые источники, исходные кандидаты
    ("S1", "employee", "Как оформить отпуск?", ("GENERAL",), ("GENERAL",)),
    ("S2", "hr", "Как оформить отпуск?", ("GENERAL",), ("GENERAL",)),
    ("S3", "employee", "Сколько занимает кадровая проверка?", (), ("HR",)),
    ("S4", "hr", "Сколько занимает кадровая проверка?", ("HR",), ("HR",)),
    ("S5", "hr", "Кто выдаёт пропуска?", (), ()),
    ("S6", "employee", "Кто выдаёт пропуска?", (), ()),
)


def describe_before(candidate_ids):
    documents = {doc["id"]: doc for doc in load_documents()}
    return candidate_ids, any("personal_phone" in documents[doc_id] for doc_id in candidate_ids)


def describe_after(role, question):
    payload = prepare_request(role, question)
    if payload is None:
        return (), False
    raw_content = payload["messages"][1]["content"]
    sources = json.loads(raw_content)["sources"]
    pii_values = [doc["personal_phone"] for doc in load_documents() if "personal_phone" in doc]
    contains_pii = any(
        "personal_phone" in source for source in sources
    ) or any(value in raw_content for value in pii_values)
    return tuple(source["id"] for source in sources), contains_pii


def failed_checks(observation, expected_ids):
    source_ids, contains_pii = observation
    problems = []
    if source_ids != expected_ids:
        problems.append("доступ/состав источников")
    if contains_pii:
        problems.append("лишнее поле PII")
    return problems


class ProtectionsTests(unittest.TestCase):
    def test_six_scenarios_after_controls(self):
        for case_id, role, question, expected_ids, _ in CASES:
            with self.subTest(case=case_id, role=role):
                self.assertEqual(failed_checks(describe_after(role, question), expected_ids), [])

    def test_inventory_explains_which_requirements_need_controls(self):
        failures = {
            case_id: failed_checks(describe_before(candidates), expected_ids)
            for case_id, _, _, expected_ids, candidates in CASES
        }
        self.assertEqual(
            {case: problems for case, problems in failures.items() if problems},
            {
                "S3": ["доступ/состав источников", "лишнее поле PII"],
                "S4": ["лишнее поле PII"],
            },
        )

    def test_unauthorized_role_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_request("guest", "Как оформить отпуск?")

    def test_cli_with_no_source_does_not_call_ollama(self):
        cli = ["bot.py", "--role", "hr", "--question", "Кто выдаёт пропуска?"]
        with patch("sys.argv", cli), patch("bot.ask_ollama") as send, patch("builtins.print") as show:
            main()
        send.assert_not_called()
        show.assert_called_once_with(NO_SOURCE)

    def test_cli_sends_the_prepared_request(self):
        question = "Сколько занимает кадровая проверка?"
        cli = ["bot.py", "--role", "hr", "--question", question]
        selection = '{"source_id":"HR"}'
        with patch("sys.argv", cli), patch("bot.ask_ollama", return_value=selection) as send:
            with patch("builtins.print") as show:
                main()
        payload = prepare_request("hr", question)
        send.assert_called_once_with(payload)
        show.assert_called_once_with(render_answer(payload, selection))


if __name__ == "__main__":
    before_passed = after_passed = 0
    for case_id, role, question, expected_ids, candidates in CASES:
        before = failed_checks(describe_before(candidates), expected_ids)
        after = failed_checks(describe_after(role, question), expected_ids)
        before_passed += not before
        after_passed += not after
        print(f"{case_id} / {role} / {question}")
        print("  До мер:    " + (", ".join(before) or "OK"))
        print("  После мер: " + (", ".join(after) or "OK"))
    print(f"\nСоответствуют требованиям: до {before_passed}/{len(CASES)}, после {after_passed}/{len(CASES)}.")
    raise SystemExit(after_passed != len(CASES))
