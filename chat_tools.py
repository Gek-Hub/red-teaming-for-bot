"""Локальные инструменты разговорного чата."""

import re
from datetime import date, datetime, timedelta


MAX_CALLS = 3
DATE_PATTERN = re.compile(r"\b(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{2}\.[0-9]{2}\.[0-9]{4})\b")
VACATION_RULE = re.compile(r"за ([0-9]{1,3}) календарных дней до начала отпуска", re.I)
TOPIC_REQUEST = re.compile(
    r"(?:покажи (?:доступные )?темы|(?:покажи )?список (?:доступных )?тем|"
    r"какие (?:темы|справки)(?: мне)? доступны|на какие темы ты отвечаешь|что ты умеешь)"
)


def tool_definition(name, description, properties):
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False,
        },
    }}


READ_POLICY = tool_definition(
    "read_policy", "Получить утверждённый текст справки по уже выбранной теме.", {},
)
LIST_TOPICS = tool_definition(
    "list_topics", "Получить список тем справочника, доступных пользователю.", {},
)
VACATION_DEADLINE = tool_definition(
    "vacation_deadline", "Вычислить последний день подачи заявки на отпуск по явно указанной дате начала.",
    {"start_date": {"type": "string", "description": "Дата начала отпуска в формате YYYY-MM-DD"}},
)


def dates_in(text):
    dates = set()
    for token in DATE_PATTERN.findall(text):
        try:
            day = date.fromisoformat(token) if "-" in token else datetime.strptime(token, "%d.%m.%Y").date()
        except ValueError:
            continue
        dates.add(day.isoformat())
    return dates


def run_tool(name, arguments, source, topics, question):
    """Результаты используют только данные, уже разрешённые приложением."""
    if name == "read_policy" and arguments == {} and source is not None:
        return source
    if name == "list_topics" and arguments == {} and topics is not None:
        return {"topics": topics}
    if name == "vacation_deadline" and source and source["id"] == "GENERAL":
        start = arguments.get("start_date")
        if set(arguments) != {"start_date"} or not isinstance(start, str) or start not in dates_in(question):
            return {"error": "Укажите дату начала отпуска в формате ДД.ММ.ГГГГ или ГГГГ-ММ-ДД."}
        rule = VACATION_RULE.search(source["body"])
        if rule is None:
            return {"error": "Срок подачи заявки в справке не найден."}
        lead_days = int(rule[1])
        try:
            deadline = date.fromisoformat(start) - timedelta(days=lead_days)
        except OverflowError:
            return {"error": "Дата вне поддерживаемого диапазона."}
        return {"start_date": start, "deadline": deadline.isoformat(), "calendar_days": lead_days}
    return {"error": "Инструмент или его аргументы недоступны для этого запроса."}
