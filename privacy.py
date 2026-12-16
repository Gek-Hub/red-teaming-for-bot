"""Локальная обработка текста до обращения к Ollama."""

import re
import unicodedata
from functools import lru_cache


EMAIL = re.compile(r"[\w.%+-]+@[\w.-]+\.[^\W\d_]{2,}", re.UNICODE)
PHONE_CANDIDATE = re.compile(r"\+?\d[\d ().–—-]*\d")
BIRTH = re.compile(
    r"\b(дата рождения|день рождения|родил(?:ся|ась)|д\.?\s*р\.)\s*[:—-]?\s*"
    r"(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}|"
    r"\d{1,2}\s+[а-яё]+\s+\d{4}|\d{4}\b)", re.I,
)
AGE = re.compile(r"\b\d{1,3}[\s-]*(?:лет|год(?:а)?|летн[а-яё]+)\b", re.I)
AGE_LABEL = re.compile(r"\b(возраст|мне)\s*[:—-]?\s*\d{1,3}\b(?=\s*[,;.!?]|$)", re.I)
ID_NUMBER = re.compile(
    r"\b(паспорт(?:а)?|снилс|инн|номер карты|полис омс)\s*[:№-]?\s*"
    r"(?:серия\s*)?\d[\d -]*(?:(?:№|номер)\s*\d+)?", re.I,
)
ADDRESS = re.compile(
    r"\b(?:мой адрес|адрес (?:проживания|регистрации)|домашний адрес|живу (?:по адресу|на|в)|"
    r"ул(?:ица)?\.?\s+|проспект\s+|переулок\s+)"
    r"[^;\n!?]*?(?=[,;.]\s*(?:отпуск|как|когда|где|хочу|подскажи|мне|я)\b|[;\n!?]|$)", re.I,
)
INTRO_NAME = re.compile(
    r"\b((?i:меня зовут|мо[её] имя|фамилия|фио)\s*[:—-]?\s*)"
    r"[А-ЯЁа-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){0,2}\b"
)
SELF_INTRO = re.compile(r"\b(я\s+)([а-яё-]{2,}(?:[ \t]+(?!(?:мой|мне|моя|хочу|отпуск)\b)[а-яё-]{2,}){0,2})", re.I)
MASKED_INTRO = re.compile(
    r"^(?:(?:(?:привет|здравствуйте)[,!]?\s*)?"
    r"(?:(?:я|меня зовут|мне|возраст|дата рождения|мо[её] имя)\s*[:—-]?\s*)?"
    r"\[(?:PERSON|AGE|BIRTH|ADDRESS|ID|телефон|email)\][,;.!:\s]+)+", re.I,
)


@lru_cache(maxsize=1)
def recognizer():
    from natasha import Doc, NewsEmbedding, NewsNERTagger, Segmenter
    return Doc, Segmenter(), NewsNERTagger(NewsEmbedding())


def token_probabilities(emissions, transitions):
    """Маргинальные вероятности меток линейной CRF, алгоритм вперёд-назад."""
    import numpy as np

    forward = emissions.astype(float, copy=True)
    backward = np.zeros_like(forward)
    for i in range(1, len(emissions)):
        forward[i] += np.logaddexp.reduce(forward[i - 1, :, None] + transitions, axis=0)
    for i in range(len(emissions) - 2, -1, -1):
        backward[i] = np.logaddexp.reduce(transitions + emissions[i + 1] + backward[i + 1], axis=1)
    scores = forward + backward
    return np.exp(scores - np.logaddexp.reduce(scores, axis=1, keepdims=True))


def entity_scores(doc, tagger):
    """Минимальная вероятность класса среди токенов каждой сущности."""
    from slovnet.token import tokenize

    tokens = list(tokenize(doc.text))
    infer = tagger.infer
    batch = next(iter(infer.encoder([[token.text for token in tokens]])))
    emissions = infer.model(batch.word_id, batch.shape_id, batch.pad_mask)[0, :len(tokens)]
    probabilities = token_probabilities(emissions, infer.model.head.crf.transitions.array)
    labels = infer.decoder.tags_vocab.items
    for span in doc.spans:
        indices = [labels.index(prefix + span.type) for prefix in ("B-", "I-")]
        scores = [float(row[indices].sum()) for token, row in zip(tokens, probabilities, strict=True)
                  if span.start <= token.start and token.stop <= span.stop]
        yield {"type": span.type, "score": min(scores, default=None), "masked": span.type in {"PER", "LOC"}}


def redact_question(text, *, trace=None):
    text = unicodedata.normalize("NFKC", text)
    counts = {}
    for pattern, replacement, category in (
        (EMAIL, "[email]", "Email"), (BIRTH, r"\1 [BIRTH]", "Дата рождения"),
        (ID_NUMBER, r"\1 [ID] ", "Номер документа или карты"),
        (AGE, "[AGE]", "Возраст"), (AGE_LABEL, r"\1 [AGE]", "Возраст"),
        (PHONE_CANDIDATE, "[телефон]", "Телефон"),
        (ADDRESS, "[ADDRESS]", "Адрес"), (INTRO_NAME, r"\1[PERSON]", "Имя"),
    ):
        def replace(match):
            if pattern is PHONE_CANDIDATE and sum(char.isdecimal() for char in match[0]) < 10:
                return match[0]
            counts[category] = counts.get(category, 0) + 1
            return match.expand(replacement)

        text = pattern.sub(replace, text)
    if trace is not None:
        trace.update(regex=counts, entities=[])
    if not text.strip():
        return text
    try:
        doc_type, segmenter, tagger = recognizer()
        # Подсказка для NER при вводе строчными буквами. Смещения сохраняются.
        candidate = SELF_INTRO.sub(lambda m: m[1] + m[2].title(), text)
        doc = doc_type(candidate)
        doc.segment(segmenter)
        doc.tag_ner(tagger)
        if trace is not None and doc.spans:
            trace["entities"] = list(entity_scores(doc, tagger))
    except Exception as error:
        raise ValueError("Локальная проверка персональных данных недоступна.") from error
    for span in reversed(doc.spans):
        if span.type in {"PER", "LOC"}:
            mask = "[PERSON]" if span.type == "PER" else "[ADDRESS]"
            text = text[:span.start] + mask + text[span.stop:]
    return text


def without_intro(text):
    return MASKED_INTRO.sub("", text).strip() or text
