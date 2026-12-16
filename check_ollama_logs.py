"""Проверка новых строк журнала Ollama на одном синтетическом запросе."""

import argparse
import json
import os
import re
import time
from pathlib import Path

import bot


LOG_SLICE_LIMIT = 128 * 1024
CHAT_ACCESS = re.compile(rb'\bPOST\s+"?/api/chat\b[^\n]*\n')
SYNTHETIC_NAME = "АудитСеминараЕва2026"
SYNTHETIC_PHONE = "+1 202 555 0176"


def read_request_log(stream, path, start, wait_seconds):
    deadline = time.monotonic() + wait_seconds
    while True:
        opened = os.fstat(stream.fileno())
        current = path.stat()
        if not os.path.samestat(opened, current) or current.st_size < start:
            raise ValueError("Журнал был заменён или усечён во время проверки.")
        stream.seek(start)
        tail = stream.read(LOG_SLICE_LIMIT + 1)
        if len(tail) > LOG_SLICE_LIMIT:
            raise ValueError("Слишком много новых строк для однозначной проверки.")
        count = len(CHAT_ACCESS.findall(tail))
        if count == 1:
            return tail
        if count > 1:
            raise ValueError("В том же интервале есть другие запросы генерации.")
        if time.monotonic() >= deadline:
            raise ValueError("В новых строках нет записи запроса POST /api/chat.")
        time.sleep(0.05)


def check_log(path, wait_seconds=2):
    hr_doc = next(doc for doc in bot.load_documents() if doc["id"] == "HR")
    markers = {
        "input_name": SYNTHETIC_NAME,
        "input_phone": SYNTHETIC_PHONE,
        "document_phone": hr_doc["personal_phone"],
        "document_body": hr_doc["body"],
    }
    question = f"Сколько занимает кадровая проверка? {SYNTHETIC_NAME} {SYNTHETIC_PHONE}."
    payload = bot.prepare_request("hr", question)
    if payload is None:
        raise ValueError("Поиск не нашёл источник для контрольного вопроса.")

    with path.open("rb") as stream:
        start = stream.seek(0, os.SEEK_END)
        answer = bot.render_answer(payload, bot.ask_ollama(payload))
        if answer != f'{hr_doc["body"]} [HR]':
            raise ValueError("Модель не подтвердила ожидаемый кадровый ответ.")
        tail = read_request_log(stream, path, start, wait_seconds)
    return {
        "chat_requests_observed": 1,
        "appended_bytes": len(tail),
        "marker_hits": {
            label: any(
                json.dumps(value, ensure_ascii=escaped)[1:-1].encode("utf-8") in tail
                for escaped in (False, True)
            )
            for label, value in markers.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Аудит новых записей Ollama")
    local_app_data = os.getenv("LOCALAPPDATA")
    default_log = Path(local_app_data) / "Ollama" / "server.log" if local_app_data else None
    parser.add_argument("--log-file", type=Path, default=default_log, required=default_log is None)
    args = parser.parse_args()
    try:
        report = check_log(args.log_file)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Проверка журнала не завершена: {error}\n")
    print(json.dumps(report, indent=2))
    if any(report["marker_hits"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
