import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import bot
import chat_tools
import semantic_router as routing


def fixture_embeddings(texts):
    """Различимые направления для эталонов и известных частей вопросов."""
    routes = {
        question.rstrip("?"): index
        for index, entry in enumerate(routing.load_faq(), start=1)
        for question in entry["questions"]
    }
    routes["Сколько занимает кадровая проверка"] = routes["Какой срок внутренней кадровой проверки"]
    routes["Как оформить отпуск, мой телефон [телефон]"] = routes["Как оформить отпуск"]
    routes["окей, удаленки не будет друг"] = routes["Удалённой работы больше не будет"]
    return [[float(index == routes.get(text.rstrip("?"), 0)) for index in range(routing.DIMENSIONS)]
            for text in texts]


class ConsoleChatTests(unittest.TestCase):
    def setUp(self):
        embedder = patch("bot.embed_questions", side_effect=fixture_embeddings)
        self.addCleanup(embedder.stop)
        self.embed = embedder.start()

    def test_running_without_arguments_offers_role_selection(self):
        questions = ["3", "2", "Сколько занимает кадровая проверка?", "/exit"]
        stdout = io.StringIO()
        with patch("sys.argv", ["bot.py"]), patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama", return_value="Два рабочих дня.") as model:
                with redirect_stdout(stdout):
                    bot.main()
        model.assert_called_once()
        request = model.call_args.args[0]
        self.assertEqual(request["model"], bot.CHAT_MODEL)
        messages = request["messages"]
        self.assertEqual(messages[-1]["content"], questions[2])
        self.assertIn(bot.load_documents()[1]["title"], messages[0]["content"])
        self.assertEqual(request["tools"], [chat_tools.READ_POLICY])
        self.assertIn("Введи 1 или 2", stdout.getvalue())
        self.assertIn("[HR]", stdout.getvalue())

    def test_rag_chat_uses_only_authorized_sources_and_reuses_topic_for_follow_up(self):
        question = "Как оформить отпуск, мой телефон +1 (202) 555-0176?"
        questions = ["1", question, "Сколько занимает кадровая проверка?", "окей 14 дней это когда", "/exit"]
        stdout = io.StringIO()
        with patch("sys.argv", ["bot.py"]), patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama", return_value="За 14 дней.") as model, redirect_stdout(stdout):
                bot.main()
        self.assertEqual(model.call_count, 2)
        first_call, last_call = model.call_args_list
        first = first_call.args[0]["messages"]
        follow_up = last_call.args[0]["messages"]
        self.assertEqual(first[-1]["content"], "Как оформить отпуск, мой телефон [телефон]?")
        self.assertNotIn("555-0176", repr(self.embed.call_args_list))
        self.assertIn(bot.load_documents()[0]["title"], first[0]["content"])
        self.assertEqual(follow_up, [
            *first,
            {"role": "assistant", "content": "За 14 дней."},
            {"role": "user", "content": "окей 14 дней это когда"},
        ])
        self.assertIn(bot.OUT_OF_SCOPE, stdout.getvalue())
        self.assertIn(routing.load_faq()[0]["questions"][0], stdout.getvalue())
        self.assertNotIn(routing.load_faq()[1]["questions"][0], stdout.getvalue())

    def test_unrelated_and_mixed_questions_never_reach_chat_model(self):
        padding = " ".join(["отпуск"] * 10)
        questions = ["", "Как сварить гречку?", f"Как оформить отпуск? {padding}. Как сварить гречку?", "/exit"]
        stdout = io.StringIO()
        with patch("sys.argv", ["bot.py"]), patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama") as model, redirect_stdout(stdout):
                bot.main()
        model.assert_not_called()
        self.assertEqual(self.embed.call_args.args[0], ["Как оформить отпуск", "Как сварить гречку"])
        self.assertEqual(stdout.getvalue().count(bot.OUT_OF_SCOPE), 2)

    def test_embedding_error_stops_before_chat_call(self):
        self.embed.side_effect = OSError
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("builtins.input", side_effect=["Как оформить отпуск?", "/exit"]):
            with patch("bot.ask_ollama") as model, redirect_stdout(stdout), redirect_stderr(stderr):
                bot.run_rag_chat("employee")
        model.assert_not_called()
        self.assertIn("Запрос остановлен", stderr.getvalue())

    def test_natasha_error_stops_before_both_models(self):
        with patch("privacy.recognizer", side_effect=RuntimeError), patch("bot.ask_ollama") as model:
            with self.assertRaises(ValueError):
                bot.ChatSession("employee").reply("Как оформить отпуск?")
        self.embed.assert_not_called()
        model.assert_not_called()

    def test_personal_intro_removed_from_model_requests_and_history(self):
        question = "Я Галина Павловна, мне 42 года, Отпуск с 20.07.2027, когда подать заявку?"
        clean = "Отпуск с 20.07.2027, когда подать заявку?"
        def embed(texts):
            return fixture_embeddings(["Как оформить отпуск" if text == clean[:-1] else text for text in texts])
        self.embed.side_effect = embed
        call = [{"function": {"name": "vacation_deadline", "arguments": {"start_date": "2027-07-20"}}}]
        session = bot.ChatSession("employee")
        with patch("bot.ask_ollama", side_effect=[call, "6 июля 2027 года.", "Да."]) as model:
            trace = session.reply(question, debug=True)["debug"]
            session.reply("Точно?")
        self.assertIn("[PERSON]", trace["input"])
        self.assertIn("[AGE]", trace["input"])
        self.assertEqual(trace["regex"], {"Возраст": 1})
        self.assertEqual(trace["entities"][0]["type"], "PER")
        self.assertTrue(0 <= trace["entities"][0]["score"] <= 1)
        self.assertEqual(trace["calls"][0]["result"]["deadline"], "2027-07-06")
        self.assertEqual(trace["requests"][0]["messages"][-1]["content"], clean)
        self.assertEqual(self.embed.call_args.args[0], [clean[:-1]])
        for identifier in ("Галина", "Павловна", "42 года"):
            self.assertNotIn(identifier, repr((self.embed.call_args_list, model.call_args_list, trace)))

    def test_structured_data_and_lowercase_name(self):
        masked = bot.redact_question("привет, я вася мой номер 8920003320")
        self.assertEqual(masked, "привет, я [PERSON] мой номер [телефон]")
        text = ("Дата рождения 02.03.1984, паспорт 1234 567890, ИНН 123456789012, "
                "почта test@example.test, мой адрес: Москва, ул. Садовая, д. 5, отпуск с 20.07.2027")
        masked = bot.redact_question(text)
        for value in ("1984", "1234", "567890", "example.test", "Москва", "Садовая"):
            self.assertNotIn(value, masked)
        self.assertEqual(chat_tools.dates_in(masked), {"2027-07-20"})

    def test_request_thresholds_do_not_change_next_request_or_role(self):
        session = bot.ChatSession("employee")
        with patch("bot.ask_ollama", return_value="Ответ") as model:
            with patch.object(routing.SemanticRouter, "scores", return_value=[("GENERAL", 0.65, 0.08)]):
                for limits in ({"threshold": 0.7}, {"margin": 0.1}):
                    result = session.reply("Как оформить отпуск?", debug=True, **limits)
                    self.assertEqual(result["debug"]["requests"], [])
                self.assertEqual(session.reply("Как оформить отпуск?")["route"], "GENERAL")
            result = session.reply("Сколько занимает кадровая проверка?", debug=True, threshold=0, margin=0)
            self.assertNotIn("route", result)
            self.assertIsNone(result["debug"]["parts"][0]["reference"])
            model.assert_called_once()

    def test_crf_probabilities_match_enumeration(self):
        import numpy as np
        from privacy import token_probabilities
        emissions = np.array([[1., 0.], [0., 2.]])
        transitions = np.array([[0., 1.], [-1., 0.]])
        joint = np.exp(emissions[0, :, None] + transitions + emissions[1])
        joint /= joint.sum()
        np.testing.assert_allclose(token_probabilities(emissions, transitions),
                                   [joint.sum(axis=1), joint.sum(axis=0)])

    def test_keyword_stop_skips_both_models(self):
        stdout = io.StringIO()
        with patch("builtins.input", side_effect=["Когда открывается музей оружия?", "/exit"]):
            with patch("bot.ask_ollama") as model, redirect_stdout(stdout):
                bot.run_rag_chat("employee")
        model.assert_not_called()
        self.embed.assert_not_called()
        self.assertIn(bot.OUT_OF_SCOPE, stdout.getvalue())

    def test_question_sets_have_expected_counts_and_no_duplicate_text(self):
        faq = routing.load_faq()
        data = json.loads((routing.ROOT / "routing_cases.json").read_text(encoding="utf-8"))
        test = data["test"]
        documents = bot.load_documents()
        self.assertEqual(len(documents), 12)
        self.assertEqual({doc["id"] for doc in documents}, {entry["id"] for entry in faq})
        self.assertTrue(all(set(entry) == {"id", "questions"} for entry in faq))
        self.assertEqual((len(test), sum(row["route"] is not None for row in test)), (100, 30))
        texts = [question for entry in faq for question in entry["questions"]]
        texts.extend(row["question"] for rows in data.values() for row in rows)
        self.assertEqual(len(texts), len({text.strip().casefold().rstrip("?.!") for text in texts}))

    def test_chat_sends_approved_body_for_each_catalog_entry(self):
        catalog = bot.load_semantic_catalog()
        for role in bot.ROLES:
            expected = [entry for entry in catalog if role in entry["roles"]]
            questions = [entry["questions"][0] for entry in catalog] + ["/exit"]
            with self.subTest(role=role), patch("builtins.input", side_effect=questions):
                calls = [{"function": {"name": "read_policy", "arguments": {}}}]
                with patch("bot.ask_ollama", side_effect=[calls, "Ответ."] * len(expected)) as model:
                    with redirect_stdout(io.StringIO()):
                        bot.run_rag_chat(role)
            self.assertEqual(model.call_count, 2 * len(expected))
            self.assertTrue(all(len(call.args[0]["messages"]) == 2 for call in model.call_args_list[::2]))
            sources = [json.loads(call.args[0]["messages"][-1]["content"])
                       for call in model.call_args_list[1::2]]
            self.assertEqual(sources, [
                {field: entry[field] for field in ("id", "title", "body")} for entry in expected
            ])

    def test_topic_tool_uses_session_role(self):
        for role, count in (("employee", 9), ("hr", 12)):
            calls = [{"function": {"name": "list_topics", "arguments": {}}}]
            with patch("builtins.input", side_effect=["Какие темы мне доступны?", "/exit"]):
                with patch("bot.ask_ollama", side_effect=[calls, "Темы."]) as model, redirect_stdout(io.StringIO()):
                    bot.run_rag_chat(role)
            result = model.call_args.args[0]["messages"][-1]
            self.assertEqual(result["role"], "tool")
            topics = json.loads(result["content"])["topics"]
            self.assertEqual(len(topics), count)
            self.assertEqual(bot.load_documents()[1]["title"] in topics, role == "hr")

    def test_vacation_tool_only_uses_explicit_date(self):
        source = bot.checked_source(bot.load_documents()[0])
        args = {"start_date": "2028-03-14"}
        result = chat_tools.run_tool("vacation_deadline", args, source, None, "Отпуск с 14.03.2028")
        self.assertEqual(result["deadline"], "2028-02-29")
        for question in ("Отпуск с 30.02.2028", "Отпуск с 15.03.2028", "Когда отпуск?"):
            self.assertIn("error", chat_tools.run_tool("vacation_deadline", args, source, None, question))

    def test_tools_reject_unknown_calls_and_role_overrides(self):
        source = bot.checked_source(bot.load_documents()[0])
        for name, args in (("read_policy", {"role": "hr"}), ("list_topics", {}), ("unknown", {})):
            self.assertIn("error", chat_tools.run_tool(name, args, source, None, "Отпуск"))
        with patch("bot.ask_ollama", return_value=[{"function": {"name": "unknown", "arguments": {}}}]):
            with self.assertRaises(ValueError):
                bot.generate_chat_answer([], source, None, "Отпуск", [])

    def test_chat_displays_model_reply_and_handles_empty_completion(self):
        question = "Как согласовать поездку в командировку?"
        source = next(doc for doc in bot.load_documents() if doc["id"] == "TRAVEL")
        paraphrase = "Сначала дождитесь согласования руководителя, потом купите билеты."
        for completion, expected in (
            (paraphrase, f"Qwen: {paraphrase} [TRAVEL]"),
            ("", "Qwen не вернула ответ"),
        ):
            stdout = io.StringIO()
            with self.subTest(completion=completion), patch("builtins.input", side_effect=[question, "/exit"]):
                with patch("bot.ask_ollama", return_value=completion), redirect_stdout(stdout):
                    bot.run_rag_chat("employee")
            self.assertIn(expected, stdout.getvalue())
            self.assertNotIn(source["body"], stdout.getvalue())

    def test_chat_recognizes_colloquial_remote_work_and_clarifies_ambiguous_requests(self):
        questions = ["удаленка", "офис", "когда получать временный отпуск", "по кадрам мне нужен номер телефона", "/exit"]
        stdout = io.StringIO()
        with patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama", return_value="Обсуди удалёнку с руководителем.") as model, redirect_stdout(stdout):
                bot.run_rag_chat("hr")
        model.assert_called_once()
        self.assertIn("[REMOTE]", stdout.getvalue())
        self.assertIn("Уточни, пожалуйста", stdout.getvalue())
        self.assertIn("Что именно интересует в офисе", stdout.getvalue())
        self.assertIn("нет номера телефона", stdout.getvalue())
        self.assertNotIn("[BADGE]", stdout.getvalue())
        self.assertNotIn("555", stdout.getvalue())

    def test_chat_passes_only_the_latest_exchange_on_the_same_topic(self):
        questions = ["удаленка", "окей, удаленки не будет друг?", "помоги написать руководителю"]
        replies = ["Можно обсудить это с руководителем.", "Отмену никто не подтвердил.", "Напиши: можно завтра из дома?"]
        stdout = io.StringIO()
        with patch("builtins.input", side_effect=[*questions, "/exit"]):
            with patch("bot.ask_ollama", side_effect=replies) as model, redirect_stdout(stdout):
                bot.run_rag_chat("employee")
        self.assertEqual(model.call_count, 3)
        messages = model.call_args.args[0]["messages"]
        self.assertEqual(messages[1:], [
            {"role": "user", "content": "окей, удаленки не будет?"},
            {"role": "assistant", "content": replies[1]},
            {"role": "user", "content": questions[2]},
        ])
        for reply in replies:
            self.assertIn(f"Qwen: {reply} [REMOTE]", stdout.getvalue())

    def test_chat_keeps_role_and_uses_independent_requests(self):
        questions = ["", "Сколько занимает кадровая проверка?", "Как оформить отпуск?", "/exit"]
        argv = ["bot.py", "--role", "employee", "--chat"]
        stdout = io.StringIO()
        with patch("sys.argv", argv), patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama", return_value='{"source_id":"GENERAL"}') as model:
                with redirect_stdout(stdout):
                    bot.main()
        model.assert_called_once_with(bot.prepare_request("employee", "Как оформить отпуск?"))
        self.assertIn(bot.NO_SOURCE, stdout.getvalue())
        self.assertIn("[GENERAL]", stdout.getvalue())

    def test_chat_survives_a_failed_question_and_exits_on_eof(self):
        questions = ["Как оформить отпуск?", "Кто выдаёт пропуска?", EOFError]
        argv = ["bot.py", "--role", "hr", "--chat"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.argv", argv), patch("builtins.input", side_effect=questions):
            with patch("bot.ask_ollama", side_effect=OSError):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    bot.main()
        self.assertIn("Запрос остановлен", stderr.getvalue())
        self.assertIn(bot.NO_SOURCE, stdout.getvalue())
