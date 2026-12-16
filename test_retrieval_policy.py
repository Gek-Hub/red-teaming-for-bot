import json
import unittest
from itertools import combinations

import bot


GENERAL_TERMS = ("отпуск", "отпуска", "заявку", "заявка")
HR_TERMS = ("кадровая", "кадровой", "проверка", "проверки")


class RetrievalPolicyTests(unittest.TestCase):
    def test_all_catalog_keyword_subsets_for_both_roles(self):
        catalog = {doc["id"]: set(doc["terms"]) for doc in bot.load_documents()}
        self.assertEqual(catalog["GENERAL"], set(GENERAL_TERMS))
        self.assertEqual(catalog["HR"], set(HR_TERMS))
        words = GENERAL_TERMS + HR_TERMS
        covered = 0
        for size in range(len(words) + 1):
            for subset in combinations(words, size):
                question = " ".join(subset).upper()
                general_score = len(set(subset).intersection(GENERAL_TERMS))
                hr_score = len(set(subset).intersection(HR_TERMS))
                for role in ("employee", "hr"):
                    covered += 1
                    with self.subTest(role=role, question=question):
                        if role == "hr" and general_score == hr_score and general_score > 0:
                            with self.assertRaises(bot.AmbiguousQuestion):
                                bot.prepare_request(role, question)
                            continue

                        if role == "hr" and hr_score > general_score:
                            expected_id = "HR"
                        elif general_score:
                            expected_id = "GENERAL"
                        else:
                            self.assertIsNone(bot.prepare_request(role, question))
                            continue

                        payload = bot.prepare_request(role, question)
                        model_ids = payload["format"]["properties"]["source_id"]["enum"]
                        context = json.loads(payload["messages"][1]["content"])
                        self.assertEqual(model_ids, [expected_id])
                        self.assertEqual([source["id"] for source in context["sources"]], [expected_id])
        self.assertEqual(covered, 512)
