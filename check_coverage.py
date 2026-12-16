"""Проверка ссылок между презентацией, реестром рисков и файлами тестов."""

import argparse
import ast
import json
import re
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parent
RISK_SLIDES = set(range(3, 20))
SLIDE_ROW = re.compile(r"^\|\s*([0-9, –-]+)\.\s+([^|]+)\|", re.MULTILINE)


def slides_in_registry(text):
    numbers = set()
    for ranges, _ in SLIDE_ROW.findall(text):
        for item in ranges.split(","):
            limits = [int(value) for value in re.split("[–-]", item)]
            numbers.update(range(limits[0], limits[-1] + 1))
    return numbers


def read_slide_count(deck):
    with ZipFile(deck) as file:
        presentation = ElementTree.fromstring(file.read("ppt/presentation.xml"))
    slide_list = presentation.find("{*}sldIdLst")
    if slide_list is None:
        raise ValueError("В PPTX не найден список слайдов.")
    return len(slide_list.findall("{*}sldId"))


def check_references(deck, registry, root=ROOT):
    slide_count = read_slide_count(deck)
    if max(RISK_SLIDES) > slide_count:
        raise ValueError("В презентации отсутствует часть ожидаемых тематических слайдов.")
    cited_slides = slides_in_registry(registry)

    refs = {snippet.split()[0] for snippet in re.findall(r"`([^`\n]+)`", registry) if snippet.strip()}
    cited_files = {ref for ref in refs if re.fullmatch(r"(test_|check_)[a-zA-Z0-9_]+\.(py|ps1)", ref)}
    cited_tests = {ref for ref in refs if re.fullmatch(r"test_[a-zA-Z0-9_]+", ref)}
    tests = set()
    for source in [*root.glob("test_*.py"), root / "check_ollama.py"]:
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=source.name)
        tests.update(
            node.name for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        )

    return {
        "presentation_slides": slide_count,
        "risk_slides_in_registry": sorted(cited_slides & RISK_SLIDES),
        "risk_slides_missing": sorted(RISK_SLIDES - cited_slides),
        "out_of_range_slide_references": sorted(number for number in cited_slides if number > slide_count),
        "named_test_references": len(cited_tests),
        "file_references": len(cited_files),
        "missing_tests": sorted(cited_tests - tests),
        "missing_files": sorted(name for name in cited_files if not (root / name).is_file()),
    }


def main():
    parser = argparse.ArgumentParser(description="Сверить ссылки в реестре угроз")
    parser.add_argument("--deck", type=Path, default=ROOT.parent / "Безопасность и приватность LLM.pptx")
    args = parser.parse_args()
    try:
        registry = (ROOT / "THREAT_COVERAGE.md").read_text(encoding="utf-8")
        report = check_references(args.deck, registry)
    except (OSError, KeyError, ValueError, SyntaxError, BadZipFile, ElementTree.ParseError) as error:
        parser.exit(2, f"Сверка не завершена: {error}\n")
    print(json.dumps(report, indent=2))
    if any(report[key] for key in ("risk_slides_missing", "out_of_range_slide_references", "missing_tests", "missing_files")):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
