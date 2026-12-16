"""Подбор порога на calibration и независимый прогон 100 вопросов."""

import argparse
import json
import subprocess
import sys

import bot
import semantic_router as routing


def assess(router, rows, scores, threshold, margin):
    results = {"correct_allowed": 0, "wrong_route": 0, "false_reject": 0,
               "correct_blocked": 0, "false_allow": 0}
    errors = []
    for index, (row, response) in enumerate(zip(rows, scores, strict=True), start=1):
        prediction = router.decide(response, row["role"], threshold, margin)
        expected = row["route"]
        if expected is None:
            bucket = "correct_blocked" if prediction is None else "false_allow"
        elif prediction is None:
            bucket = "false_reject"
        else:
            bucket = "correct_allowed" if expected == prediction else "wrong_route"
        results[bucket] += 1
        if not bucket.startswith("correct"):
            errors.append({"case": index, "expected": expected, "actual": prediction})
    return results, errors


def check_live(rows):
    results = {"answered": 0, "blocked": 0, "errors": []}
    for role, selection in (("employee", "1"), ("hr", "2")):
        cases = [(index, row) for index, row in enumerate(rows, start=1) if row["role"] == role]
        dialogue = "\n".join([selection, *(row["question"] for _, row in cases), "/exit", ""])
        process = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(routing.ROOT / "bot.py")],
            input=dialogue, encoding="utf-8", capture_output=True, check=True, timeout=180,
        )
        outputs = process.stdout.split("Вы: ")[1:-1]
        if len(outputs) != len(cases) or process.stderr:
            raise SystemExit(f"Чат завершился с ошибкой при проверке роли {role}.")
        for (index, row), output in zip(cases, outputs, strict=True):
            output = "\n".join(line for line in output.splitlines() if not line.startswith("Инструмент · "))
            route = row["route"]
            if route is None and output.startswith(bot.OUT_OF_SCOPE):
                results["blocked"] += 1
            elif route is not None and output.startswith("Qwen: ") and output.rstrip().endswith(f"[{route}]"):
                results["answered"] += 1
            else:
                results["errors"].append({"case": index, "expected": route})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--calibrate", action="store_true", help="Подобрать параметры только на calibration")
    modes.add_argument("--live", action="store_true", help="Прогнать все вопросы через чат с Ollama")
    args = parser.parse_args()
    data = json.loads((routing.ROOT / "routing_cases.json").read_text(encoding="utf-8"))
    if args.live:
        result = check_live(data["test"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["errors"]:
            raise SystemExit(1)
        return
    router = routing.SemanticRouter(bot.embed_questions, bot.load_semantic_catalog())
    split = "calibration" if args.calibrate else "test"
    rows = data[split]
    scores = router.batch_scores([bot.redact_question(row["question"]) for row in rows])
    threshold, margin = routing.THRESHOLD, routing.MARGIN
    if args.calibrate:
        candidates = []
        for raw in range(40, 91):
            for gap in (0.01, 0.02, 0.03, 0.04, 0.05, 0.06):
                bar = raw / 100
                result, _ = assess(router, rows, scores, bar, gap)
                candidates.append((
                    -result["false_allow"], -result["wrong_route"], result["correct_allowed"],
                    bar, gap,
                ))
        *_, threshold, margin = max(candidates)
    result, errors = assess(router, rows, scores, threshold, margin)
    print(json.dumps({"split": split, "threshold": threshold, "margin": margin,
                      **result, "errors": errors}, ensure_ascii=False, indent=2))
    if not args.calibrate and errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
