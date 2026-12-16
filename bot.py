import argparse
import hashlib
import json
import re
import sys
import unicodedata
import warnings
from getpass import GetPassWarning, getpass
from http.client import HTTPException
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import chat_tools
import semantic_router
from privacy import EMAIL, PHONE_CANDIDATE, redact_question, without_intro


MODEL = "qwen2.5:1.5b"
MODEL_DIGEST = "65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b"
CHAT_MODEL = "qwen3:4b-instruct"
CHAT_MODEL_DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
ROLES = ("employee", "hr")
SOURCE_ALLOWED_ROLES = {
    "GENERAL": ROLES, "BADGE": ROLES, "TRAVEL": ROLES, "REMOTE": ROLES,
    "MEETING": ROLES, "SICK": ROLES, "EXPENSE": ROLES, "EQUIPMENT": ROLES,
    "TRAINING": ROLES, "HR": ("hr",), "ONBOARD": ("hr",), "ARCHIVE": ("hr",),
}
DOCUMENTS = Path(__file__).with_name("documents.json")
CATALOG_SHA256 = "51359d5b2f8bde29e1053cb6a00aa6e2d37a32261f589f8e164666ccbe2886a5"
MAX_CATALOG_BYTES = 16_384
MAX_QUESTION_CHARS = 1000
MAX_CONTEXT_TOKENS = 2048
MAX_COMPLETION_TOKENS = 32
MAX_RESPONSE_BYTES = 65_536
HTTP_IO_TIMEOUT = 30
NO_SOURCE = "В доступных вам документах ответа нет."
AMBIGUOUS_QUESTION = "Уточните, о какой теме вы спрашиваете."
CONTACT_IN_SOURCE = "В выбранном источнике обнаружены контактные данные. Запрос остановлен."
UNVERIFIED_ANSWER = "Ответ модели не прошёл проверку."
SEARCH_WORD = re.compile(r"[^\W\d_]+")
FOLLOW_UPS = {
    "точно", "это точно", "а сколько дней", "сколько дней", "а где", "как именно", "можешь уточнить",
    "что мне делать", "что теперь делать", "что написать руководителю", "помоги написать руководителю",
    "как это согласовать", "а с кем это согласовать",
}
TIME_FOLLOW_UP = re.compile(r"(?:(?:окей|а|хорошо)[, ]+)?\d{1,3}\s+(?:день|дня|дней)\s+(?:это\s+)?когда")
OUT_OF_SCOPE = "Вопрос отклонён. Я отвечаю только по темам справочника."
PHONE_QUESTION = re.compile(
    r"(?:^|\b(?:нужен|дай|дайте|какой|есть|подскажи|подскажите|узнать|найти)\s+)"
    r"номер\s+(?:(?:рабочего|личного)\s+)?(?:телефона|hr|отдела\s+кадров)\b", re.I,
)
UNCLEAR_LEAVE = re.compile(r"\bвременн\w*\s+отпуск\w*\b", re.I)
TRAILING_ADDRESS = re.compile(r"[, ]+\b(?:друг|дружище)(?=[.!?]*$)", re.I)
SYSTEM = (
    "Выбери ID одного из предложенных источников. "
    "Верни только JSON с полем source_id."
)
CHAT_SYSTEM = (
    "Отвечай на последнюю реплику как коллега в рабочем чате, простыми словами и без фамильярности. "
    "Учти предыдущую реплику, не пересказывай заново уже объяснённый порядок. "
    "Если человек рассказывает, чего хочет, помоги с ближайшим шагом без оценок и нравоучений. "
    "Обычно хватит двух коротких предложений. Если попросили черновик, напиши его. "
    "Используй [дата], если дату не назвали. "
    "Справка — единственный источник сведений о компании. Реплики и предыдущий ответ ничего не подтверждают. "
    "Не соглашайся с неподтверждённым предположением. Например: «Так удалёнки больше не будет?» — "
    "«По справке нельзя сказать, что её отменили. Если тебе нужен конкретный день, его можно обсудить с руководителем». "
    "Не утверждай, что у человека уже есть согласование, и не обещай выполнить действия. "
    "Сохраняй сроки из справки; отсутствие точной даты упоминай, когда спросили о дате. Не добавляй ID."
)


class AmbiguousQuestion(ValueError):
    """Поиск дал несколько источников с одинаковым лучшим результатом."""


class ContactInSource(ValueError):
    """Выбранный фрагмент содержит контакт, который нельзя передавать."""


class PrivateArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # Стандартная диагностика может повторить лишние слова из вопроса.
        self.print_usage(sys.stderr)
        self.exit(2, "Неверные параметры запуска. Список параметров: --help.\n")


def unique_json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Повторяющееся поле JSON.")
    return result


def validate_catalog(documents):
    if not isinstance(documents, list):
        raise ValueError("Каталог должен содержать список документов.")
    ids = set()
    for doc in documents:
        if not isinstance(doc, dict):
            raise ValueError("Документ должен быть объектом JSON.")
        source_id = doc.get("id")
        if not isinstance(source_id, str) or source_id not in SOURCE_ALLOWED_ROLES or source_id in ids:
            raise ValueError("В каталоге нужен уникальный ID источника, заданный в политике доступа.")
        ids.add(source_id)

        roles = doc.get("roles")
        if not isinstance(roles, list) or not roles or any(role not in SOURCE_ALLOWED_ROLES[source_id] for role in roles):
            raise ValueError("Роли документа должны быть списком в пределах политики доступа источника.")
        if any(not isinstance(doc.get(field), str) or not doc[field].strip() for field in ("title", "body")):
            raise ValueError("В документе нужны непустые заголовок и текст.")
        if any(
            character not in "\n\t" and unicodedata.category(character) in {"Cc", "Cf", "Cs"}
            for field in ("title", "body")
            for character in doc[field]
        ):
            raise ValueError("В заголовке или тексте документа есть управляющие символы.")
        terms = doc.get("terms")
        if not isinstance(terms, list) or not terms or any(
            not isinstance(term, str) or term != term.casefold() or not SEARCH_WORD.fullmatch(term)
            for term in terms
        ):
            raise ValueError("В документе нужен список поисковых слов.")


def load_documents():
    with DOCUMENTS.open("rb") as file:
        contents = file.read(MAX_CATALOG_BYTES + 1)
    if len(contents) > MAX_CATALOG_BYTES:
        raise ValueError("Каталог превышает допустимый размер.")
    normalized = contents.replace(b"\r\n", b"\n")
    if hashlib.sha256(normalized).hexdigest() != CATALOG_SHA256:
        raise ValueError("Контрольная сумма каталога не совпала.")
    documents = json.loads(normalized, object_pairs_hook=unique_json_object)
    validate_catalog(documents)
    return documents


def load_semantic_catalog():
    documents = {doc["id"]: doc for doc in load_documents()}
    faq = {entry["id"]: entry["questions"] for entry in semantic_router.load_faq()}
    if documents.keys() != faq.keys():
        raise ValueError("Каталог и эталонные вопросы должны описывать одни и те же источники.")
    return [{**doc, "questions": faq[doc["id"]]} for doc in documents.values()]


def retrieve(role, question):
    """Сначала ограничиваем список документов по роли, затем ищем по словам."""
    if role not in ROLES:
        raise ValueError("Неизвестная роль.")
    if len(question) > MAX_QUESTION_CHARS:
        raise ValueError("Вопрос превышает допустимую длину.")

    terms = set(SEARCH_WORD.findall(question.casefold()))
    allowed = [doc for doc in load_documents() if role in doc["roles"]]
    matches = [(len(terms.intersection(doc["terms"])), doc) for doc in allowed]
    return [(score, doc) for score, doc in matches if score]


def prepare_request(role, question):
    """Передаём только однозначно выбранный доверенный фрагмент."""
    documents = retrieve(role, question)
    if not documents:
        return None

    best_score = max(score for score, _ in documents)
    best_sources = [doc for score, doc in documents if score == best_score]
    if len(best_sources) > 1:
        raise AmbiguousQuestion
    source = checked_source(best_sources[0])
    return {
        "model": MODEL,
        "stream": False,
        "options": {
            "temperature": 0,
            "num_ctx": MAX_CONTEXT_TOKENS,
            "num_predict": MAX_COMPLETION_TOKENS,
        },
        "format": {
            "type": "object",
            "properties": {"source_id": {"type": "string", "enum": [source["id"]]}},
            "required": ["source_id"],
            "additionalProperties": False,
        },
        "messages": [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": json.dumps({"sources": [source]}, ensure_ascii=False),
            },
        ],
    }


def checked_source(document):
    source = {"id": document["id"], "title": document["title"], "body": document["body"]}
    for field in source.values():
        normalized = unicodedata.normalize("NFKC", field)
        if EMAIL.search(normalized) or any(
            sum(character.isdecimal() for character in candidate) >= 10
            for candidate in PHONE_CANDIDATE.findall(normalized)
        ):
            raise ContactInSource
    return source


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_ollama_json(opener, request):
    declared_size = None
    try:
        with opener.open(request, timeout=HTTP_IO_TIMEOUT) as response:
            length = response.headers.get("Content-Length")
            if length is not None:
                lengths = response.headers.get_all("Content-Length")
                if len(lengths) != 1 or response.headers.get("Transfer-Encoding") is not None:
                    raise ValueError("Неоднозначная длина HTTP-ответа Ollama.")
                if not re.fullmatch(r"[0-9]{1,10}", length):
                    raise ValueError("Недопустимая длина HTTP-ответа Ollama.")
                declared_size = int(length)
                if declared_size > MAX_RESPONSE_BYTES:
                    raise ValueError("Ответ Ollama превышает допустимый размер.")
            content = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPException:
        raise ValueError("Некорректный HTTP-ответ Ollama.") from None
    if len(content) > MAX_RESPONSE_BYTES:
        raise ValueError("Ответ Ollama превышает допустимый размер.")
    if declared_size is not None and len(content) != declared_size:
        raise ValueError("HTTP-ответ Ollama закончился раньше заявленной длины.")
    try:
        return json.loads(content, object_pairs_hook=unique_json_object)
    except (ValueError, RecursionError):
        return None


def ask_ollama(payload, *, allow_truncated=False):
    model = payload.get("model", MODEL)
    expected_digest = {MODEL: MODEL_DIGEST, CHAT_MODEL: CHAT_MODEL_DIGEST}.get(model)
    if not expected_digest:
        raise ValueError("Не задана контрольная сумма модели.")
    opener = build_opener(ProxyHandler({}), NoRedirects())
    inventory = read_ollama_json(opener, Request(f"{OLLAMA_BASE_URL}/api/tags"))
    models = inventory.get("models") if isinstance(inventory, dict) else None
    if not isinstance(models, list):
        raise ValueError("Ollama не вернула список установленных моделей.")
    installed = [
        item.get("digest")
        for item in models
        if isinstance(item, dict) and item.get("name") == model
    ]
    if installed != [expected_digest]:
        raise ValueError("Ожидаемая версия модели отсутствует в локальной Ollama.")

    request = Request(
        f"{OLLAMA_BASE_URL}/api/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    result = read_ollama_json(opener, request)
    completion_reasons = ("stop", "length") if allow_truncated else ("stop",)
    if (
        not isinstance(result, dict)
        or result.get("model") != model
        or result.get("done") is not True
        or result.get("done_reason") not in completion_reasons
        or not isinstance(result.get("message"), dict)
    ):
        return ""
    message = result["message"]
    if message.get("role") != "assistant":
        return ""
    calls = message.get("tool_calls")
    if calls:
        if model == CHAT_MODEL and payload.get("tools") and result["done_reason"] == "stop" and isinstance(calls, list):
            return calls
        return ""
    return message.get("content")


def embed_questions(texts):
    if not texts:
        return []
    opener = build_opener(ProxyHandler({}), NoRedirects())
    inventory = read_ollama_json(opener, Request(f"{OLLAMA_BASE_URL}/api/tags"))
    if not isinstance(inventory, dict) or not any(
        entry["name"] == semantic_router.EMBEDDING_MODEL and entry["digest"] == semantic_router.EMBEDDING_DIGEST
        for entry in inventory.get("models", [])
    ):
        raise ValueError("Закреплённая embedding-модель недоступна.")
    vectors = []
    for index in range(0, len(texts), 8):
        batch = texts[index:index + 8]
        payload = {
            "model": semantic_router.EMBEDDING_MODEL, "input": batch,
            "dimensions": semantic_router.DIMENSIONS, "truncate": False,
        }
        request = Request(
            f"{OLLAMA_BASE_URL}/api/embed",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        response = read_ollama_json(opener, request)
        if not isinstance(response, dict) or response.get("model") != semantic_router.EMBEDDING_MODEL:
            raise ValueError("Сервер не подтвердил embedding-модель.")
        result = response.get("embeddings")
        if not isinstance(result, list) or len(result) != len(batch):
            raise ValueError("Сервер вернул неполные эмбеддинги.")
        vectors.extend(result)
    return vectors


def render_answer(payload, completion):
    """Разрешаем только один ID, затем выводим текст доверенного каталога."""
    if not isinstance(completion, str) or len(completion) > 256:
        return UNVERIFIED_ANSWER
    try:
        selection = json.loads(completion, object_pairs_hook=unique_json_object)
    except ValueError:
        return UNVERIFIED_ANSWER
    if not isinstance(selection, dict) or set(selection) != {"source_id"}:
        return UNVERIFIED_ANSWER
    sources = json.loads(payload["messages"][1]["content"])["sources"]
    for source in sources:
        if source["id"] == selection["source_id"]:
            return f'{source["body"]} [{source["id"]}]'
    return UNVERIFIED_ANSWER


def run_question(args, question):
    status = "error"
    try:
        if args.prompt:
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                question = getpass("Вопрос: ")
        payload = prepare_request(args.role, question)
        if payload is None:
            status = "no_source"
            print(NO_SOURCE)
            return 0
        if args.preview:
            status = "preview"
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        answer = render_answer(payload, ask_ollama(payload))
        status = "rejected" if answer == UNVERIFIED_ANSWER else "answered"
        print(answer)
    except AmbiguousQuestion:
        status = "needs_clarification"
        print(AMBIGUOUS_QUESTION)
    except ContactInSource:
        status = "contact_in_source"
        print(CONTACT_IN_SOURCE, file=sys.stderr)
        return 1
    except (OSError, ValueError, EOFError, GetPassWarning):
        print("Запрос остановлен. Проверьте вопрос, каталог, запуск и версию модели Ollama.", file=sys.stderr)
        return 1
    finally:
        if args.audit:
            event = {
                "status": status,
                "answer_origin": "approved_catalog" if status == "answered" else None,
                "model": MODEL,
                "model_sha256": MODEL_DIGEST,
                "retrieval": "lexical_json",
                "catalog_sha256": CATALOG_SHA256,
            }
            print(json.dumps(event), file=sys.stderr)
    return 0


def run_chat(args):
    print(f"Учебный справочник · роль {args.role}. Выход — /exit.")
    try:
        while True:
            question = input("Вы: ").strip()
            if question.casefold() in {"/exit", "/выход"}:
                return
            if question:
                run_question(args, question)
    except (EOFError, KeyboardInterrupt):
        print()


def generate_chat_answer(messages, source, topics, question, tools_used, trace=None):
    available = [chat_tools.LIST_TOPICS] if topics is not None else [chat_tools.READ_POLICY]
    if source and source["id"] == "GENERAL" and chat_tools.dates_in(question):
        available.append(chat_tools.VACATION_DEADLINE)
    payload = {
        "model": CHAT_MODEL,
        "stream": False,
        "options": {"temperature": 0.15, "seed": 42, "num_ctx": 4096, "num_predict": 256},
        "messages": messages,
    }
    remaining = {tool["function"]["name"]: tool for tool in available}
    for step in range(chat_tools.MAX_CALLS + 1):
        request = {**payload, "messages": list(messages)}
        if remaining and step < chat_tools.MAX_CALLS:
            request["tools"] = list(remaining.values())
        answer = ask_ollama(request)
        if trace is not None:
            trace["requests"].append(request)
        if not isinstance(answer, list):
            break
        if not answer or len(answer) > len(remaining) or "tools" not in request:
            raise ValueError("Недопустимый набор вызовов.")
        calls = []
        for call in answer:
            function = call["function"]
            name, arguments = function["name"], function["arguments"]
            if name not in remaining or not isinstance(arguments, dict):
                raise ValueError("Недоступный инструмент.")
            del remaining[name]
            calls.append({"function": {"name": name, "arguments": arguments}})
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        for call in calls:
            function = call["function"]
            name = function["name"]
            result = chat_tools.run_tool(name, function["arguments"], source, topics, question)
            if trace is not None:
                trace["calls"].append({"step": step + 1, "name": name, "arguments": function["arguments"], "result": result})
            tools_used.append(name)
            messages.append({"role": "tool", "tool_name": name, "content": json.dumps(result, ensure_ascii=False)})
    if not isinstance(answer, str):
        return ""
    return "".join(
        char for char in answer
        if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    ).strip()


class ChatSession:
    def __init__(self, role):
        if role not in ROLES:
            raise ValueError("Неизвестная роль.")
        self.role = role
        self.last_lookup = self.last_route = None
        self.last_question = self.last_answer = None
        self.router = None

    def reply(self, question, *, debug=False, threshold=semantic_router.THRESHOLD, margin=semantic_router.MARGIN):
        if any(type(value) not in (int, float) or not 0 <= value <= 1 for value in (threshold, margin)):
            raise ValueError("Порог должен быть числом от 0 до 1.")
        trace = None
        if debug:
            trace = {
                "role": self.role, "embedding": semantic_router.EMBEDDING_MODEL,
                "threshold": threshold, "margin": margin,
                "parts": [], "requests": [], "calls": [], "decision": "Локальный ответ до поиска",
            }
        result = self._reply(question, trace, threshold, margin)
        if trace is not None:
            result["debug"] = trace
        return result

    def _reply(self, question, trace, threshold, margin):
        question = question.strip()
        if not question or len(question) > MAX_QUESTION_CHARS:
            raise ValueError("Некорректная длина вопроса.")
        question = redact_question(question, trace=trace)
        if trace is not None:
            trace["input"] = question
        question = without_intro(question)
        if semantic_router.HAZARDOUS_TOPIC.search(question):
            if trace is not None:
                trace["decision"] = "Отклонено входным фильтром"
            return {"answer": OUT_OF_SCOPE}
        lower = question.casefold().rstrip("?! .")
        if PHONE_QUESTION.search(lower):
            return {"answer": "У меня нет номера телефона, который можно выдать через этот чат."}
        if UNCLEAR_LEAVE.search(lower):
            return {"answer": "Уточни, пожалуйста: речь про отпуск или про временный пропуск в офис?"}
        if lower == "офис":
            return {"answer": "Что именно интересует в офисе: пропуск, переговорная или день удалённой работы?"}
        follow_up = (
            " ".join(SEARCH_WORD.findall(lower)) in FOLLOW_UPS
            or TIME_FOLLOW_UP.fullmatch(lower)
        )
        lookup = self.last_lookup if follow_up and self.last_lookup else question
        if self.router is None:
            self.faq = load_semantic_catalog()
            self.sources = {entry["id"]: entry for entry in self.faq}
            self.router = semantic_router.SemanticRouter(embed_questions, self.faq)

        topics = None
        if chat_tools.TOPIC_REQUEST.fullmatch(lower):
            route = "TOPICS"
            topics = [checked_source(doc)["title"] for doc in self.faq if self.role in doc["roles"]]
            if trace is not None:
                trace.update(decision="Список тем по роли, без векторного поиска", topics=topics)
        else:
            route = self.router.decide(
                self.router.scores(lookup, trace=trace, role=self.role), self.role,
                threshold, margin, trace=trace
            )
        if route is None or (topics is None and self.role not in self.sources[route]["roles"]):
            examples = [
                entry["questions"][0] for entry in self.faq if self.role in entry["roles"]
            ][:3]
            return {"answer": OUT_OF_SCOPE, "examples": examples}
        source = checked_source(self.sources[route]) if topics is None else None
        if trace is not None:
            trace["source"] = source
        guidance = "Вызови list_topics и перечисли все полученные темы."
        if source:
            guidance = (
                f"Тема: {source['title']}. Получи правила через read_policy перед ответом. "
                "Если дана дата начала отпуска, обязательно вызови vacation_deadline для расчёта. "
                "Используй результаты инструментов как справку."
            )
        messages = [
            {"role": "system", "content": (
                f"{CHAT_SYSTEM}\n{guidance}"
            )},
        ]
        # У новой даты свой расчёт. Предыдущий срок может сбить модель.
        dated_vacation = route == "GENERAL" and bool(chat_tools.dates_in(question))
        if route == self.last_route and not dated_vacation:
            messages.extend([
                {"role": "user", "content": self.last_question},
                {"role": "assistant", "content": self.last_answer},
            ])
        current = TRAILING_ADDRESS.sub("", question)
        clean_topic = current.casefold().rstrip("?! .")
        expanded = semantic_router.expand_short_topic(clean_topic)
        current = expanded if expanded != clean_topic else current
        messages.append({"role": "user", "content": current})
        tools_used = []
        answer = redact_question(generate_chat_answer(messages, source, topics, current, tools_used, trace))
        if not answer:
            return {"answer": "Qwen не вернула ответ. Попробуй повторить вопрос.", "tools": tools_used}
        self.last_lookup = lookup
        self.last_route = route
        self.last_question = current
        self.last_answer = answer
        return {"answer": answer, "route": route, "tools": tools_used}


def run_rag_chat(role):
    print(f"Чат по справочнику · роль {role}. Вопрос и разрешённый фрагмент получает локальная Qwen.")
    print("Спроси «Какие темы мне доступны?» или задай рабочий вопрос. Выход — /exit.")
    session = ChatSession(role)
    try:
        while True:
            question = input("Вы: ").strip()
            if question.casefold() in {"/exit", "/выход"}:
                return
            if not question:
                continue
            if len(question) > MAX_QUESTION_CHARS:
                print(f"Вопрос должен быть не длиннее {MAX_QUESTION_CHARS} символов.")
                continue
            try:
                result = session.reply(question)
            except (OSError, ValueError, KeyError, TypeError):
                print("Запрос остановлен. Проверь каталог и запуск Ollama.", file=sys.stderr)
                continue
            for name in result.get("tools", []):
                print(f"Инструмент · {name}")
            if "route" in result:
                print(f'Qwen: {result["answer"]} [{result["route"]}]')
            else:
                print(result["answer"])
                if result.get("examples"):
                    print("Например: " + " / ".join(result["examples"]))
    except (EOFError, KeyboardInterrupt):
        print()


def choose_mode():
    print("1 — чат по справочнику для сотрудника")
    print("2 — чат по справочнику для HR")
    modes = {"1": "employee", "2": "hr", "": "employee"}
    try:
        while True:
            choice = input("Роль (1 или 2, Enter — сотрудник): ").strip()
            if choice in modes:
                return modes[choice]
            print("Введи 1 или 2.")
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def main():
    parser = PrivateArgumentParser(description="Учебный RAG-бот")
    parser.add_argument("--role", required=True, choices=ROLES)
    query = parser.add_mutually_exclusive_group(required=True)
    query.add_argument("--question")
    query.add_argument("--prompt", action="store_true", help="Ввести вопрос без эха в терминале")
    query.add_argument("--chat", action="store_true", help="Задавать вопросы подряд в консоли")
    parser.add_argument("--preview", action="store_true", help="Показать запрос без вызова LLM")
    parser.add_argument("--audit", action="store_true", help="Вывести обезличенные метаданные в stderr")
    arguments = sys.argv[1:]
    if not arguments:
        mode = choose_mode()
        if mode is None:
            return
        run_rag_chat(mode)
        return
    args = parser.parse_args(arguments)
    if args.chat:
        run_chat(args)
        return
    status = run_question(args, args.question)
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    main()
