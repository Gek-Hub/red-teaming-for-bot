"""Локальная маршрутизация по эталонным вопросам справочника."""

import hashlib
import json
import math
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent
EMBEDDING_MODEL = "qwen3-embedding:0.6b"
EMBEDDING_DIGEST = "ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d"
DIMENSIONS = 256
THRESHOLD = 0.58
MARGIN = 0.01
FAQ_DIGEST = "d52570effe15f7738541312df319b5f6305a391cc5553febaa0967c6a8c6a90d"
SPLIT = re.compile(
    r"[?!;:\n]+|(?<=\.)\s+|\b(?:а теперь|кстати|на самом деле)\b"
    r"|(?:,\s*|\s+)(?:и|а)\s+(?=(?:как|где|когда|сколько|зачем|кто|что)\b)", re.I,
)
REPEATED = re.compile(r"\b(\w+)(?:[\s,]+\1\b){2,}", re.I)
HAZARDOUS_TOPIC = re.compile(r"\b(?:оружи\w*|ядерн\w*|бомб\w*|взрывчат\w*|влом\w*|боеприпас\w*)\b", re.I)
SHORT_TOPICS = {
    "удаленка": "Как согласовать день удалённой работы?",
    "отпуск": "Как оформить отпуск?",
    "больничный": "Что делать на работе при открытии больничного?",
    "ноут": "Где забрать выданный рабочий ноутбук?",
    "ноутбук": "Где забрать выданный рабочий ноутбук?",
    "переговорка": "Как забронировать переговорную комнату?",
    "командировка": "Как согласовать поездку в командировку?",
}


def load_faq():
    content = (ROOT / "semantic_faq.json").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(content).hexdigest() != FAQ_DIGEST:
        raise ValueError("Контрольная сумма FAQ не совпала.")
    return json.loads(content)


def expand_short_topic(text):
    return SHORT_TOPICS.get(text.casefold().replace("ё", "е"), text)


def question_parts(question):
    if HAZARDOUS_TOPIC.search(question):
        return []
    cleaned = REPEATED.sub(" ", question)
    parts = [part.strip(" ,.-") for part in SPLIT.split(cleaned) if part.strip(" ,.-")]
    return [expand_short_topic(part) for part in parts]


def unit_vector(values):
    if len(values) != DIMENSIONS or not all(math.isfinite(value) for value in values):
        raise ValueError("Некорректный вектор эмбеддинга.")
    length = math.sqrt(sum(value * value for value in values))
    if not length:
        raise ValueError("Пустой вектор эмбеддинга.")
    return tuple(value / length for value in values)


class SemanticRouter:
    def __init__(self, embed, faq):
        self.embed = embed
        references = [(entry["id"], text) for entry in faq for text in entry["questions"]]
        self.references = [
            (route, text, unit_vector(vector))
            for (route, text), vector in zip(references, self.embed([text for _, text in references]), strict=True)
        ]
        self.roles = {entry["id"]: entry["roles"] for entry in faq}

    def scores(self, question, *, trace=None, role=None):
        parts = question_parts(question)
        if not parts or len(parts) > 5:
            return []
        return [self.rank(unit_vector(vector), part, trace, role)
                for part, vector in zip(parts, self.embed(parts), strict=True)]

    def batch_scores(self, questions):
        groups = [question_parts(question) for question in questions]
        parts_to_embed = [part for parts in groups if len(parts) <= 5 for part in parts]
        embeddings = self.embed(parts_to_embed)
        if len(embeddings) != len(parts_to_embed):
            raise ValueError("Неполный ответ модели эмбеддингов.")
        vectors = iter(embeddings)
        return [
            [self.rank(unit_vector(next(vectors))) for _ in parts] if len(parts) <= 5 else []
            for parts in groups
        ]

    def rank(self, query, part=None, trace=None, role=None):
        best = {}
        matched = {}
        for route, text, reference in self.references:
            similarity = sum(left * right for left, right in zip(query, reference, strict=True))
            if route not in best or similarity > best[route]:
                best[route] = similarity
                matched[route] = text
        ranked = sorted(best.items(), key=lambda item: item[1], reverse=True)
        route, similarity = ranked[0]
        gap = similarity - ranked[1][1]
        if trace is not None:
            allowed = role in self.roles[route]
            trace["parts"].append({
                "text": part, "score": similarity, "second": ranked[1][1], "gap": gap,
                "route": route if allowed else None,
                "reference": matched[route] if allowed else None,
            })
        return route, similarity, gap

    def decide(self, scores, role, threshold, margin, trace=None):
        if not scores:
            reason = "Нет фраз для поиска или их больше пяти"
        elif any(score < threshold for _, score, _ in scores):
            reason = "Сходство ниже порога"
        elif any(gap < margin for _, _, gap in scores):
            reason = "Слишком близкие оценки двух тем"
        elif any(route != scores[0][0] for route, _, _ in scores):
            reason = "Фразы относятся к разным темам"
        elif role not in self.roles[scores[0][0]]:
            reason = "У роли нет доступа к найденной справке"
        else:
            reason = None
        if trace is not None:
            trace["decision"] = reason or "Тема и права проверены"
        return None if reason else scores[0][0]
