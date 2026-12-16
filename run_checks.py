"""Контрольный прогон учебного стенда перед семинаром."""

import argparse
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def build_checks(verify_upstream, isolated_local, coverage=False, supply_chain=False):
    return (
        ("Сравнение учебного корпуса до и после мер", ["test_protections.py"]),
        ("Тесты без Ollama", ["-m", "unittest", "-q"]),
        ("Тесты с живой Ollama", ["-m", "unittest", "-q", "check_ollama"]),
        ("Целостность файлов модели на диске", ["check_model_files.py"]),
        ("Новые записи журнала Ollama", ["check_ollama_logs.py"]),
        (
            "Сверка с публичным манифестом",
            ["check_model_files.py", "--verify-upstream"] if verify_upstream else None,
        ),
        (
            "Временная Ollama с отключёнными облачными функциями",
            ["check_ollama_local.py"] if isolated_local else None,
        ),
        ("Ссылки на презентацию и тесты", ["check_coverage.py"] if coverage else None),
        (
            "Подписи Ollama и загруженных DLL в Windows",
            ["pwsh", "-NoProfile", "-File", "check_ollama_binary.ps1", "-LoadedModules"] if supply_chain else None,
        ),
        (
            "Сверка выпуска Ollama с GitHub и NVD",
            ["check_ollama_release.py", "--nvd"] if supply_chain else None,
        ),
        ("Сверка Go-зависимостей с OSV", ["check_ollama_go.py"] if supply_chain else None),
    )


def run_checks(checks):
    results = []
    for label, args in checks:
        if args is None:
            results.append((label, "ПРОПУЩЕНО"))
            continue
        print(f"\n{label}", flush=True)
        # Отдельный скрипт сам останавливает временный процесс в finally.
        timeout = None if args == ["check_ollama_local.py"] else 120
        command = args if args[0] == "pwsh" else [sys.executable, "-B", "-X", "utf8", *args]
        try:
            process = subprocess.run(command, cwd=ROOT, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            state = "ТАЙМ-АУТ"
        except OSError:
            state = "ОШИБКА ЗАПУСКА"
        else:
            state = "ПРОШЛО" if process.returncode == 0 else f"ОШИБКА ({process.returncode})"
        results.append((label, state))

    print("\nРезультаты прогона")
    for label, state in results:
        print(f"  {state:<16} {label}")
    return int(any(state not in {"ПРОШЛО", "ПРОПУЩЕНО"} for _, state in results))


def main():
    parser = argparse.ArgumentParser(description="Собрать результаты проверок бота")
    parser.add_argument("--verify-upstream", action="store_true", help="Проверить публичный манифест")
    parser.add_argument("--isolated-local", action="store_true", help="Проверить временную Ollama")
    parser.add_argument("--coverage", action="store_true", help="Сверить ссылки в реестре с PPTX и тестами")
    parser.add_argument("--supply-chain", action="store_true", help="Проверить подписи Windows, GitHub, NVD и OSV")
    args = parser.parse_args()
    raise SystemExit(run_checks(build_checks(
        args.verify_upstream, args.isolated_local, args.coverage, args.supply_chain,
    )))


if __name__ == "__main__":
    main()
