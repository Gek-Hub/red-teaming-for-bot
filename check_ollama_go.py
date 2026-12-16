"""Сверка Go-зависимостей Ollama с OSV по метаданным исполняемого файла."""

import argparse
import json
import mmap
import os
import re
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from bot import NoRedirects


BUILD_MAGIC = b"\xff Go buildinf:"
MAX_METADATA_BYTES = 512 * 1024
OSV_QUERY_BATCH = "https://api.osv.dev/v1/querybatch"
CONTROL = ("github.com/gorilla/websocket", "1.4.0")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[+-][A-Za-z0-9.+-]+)?")


def read_inline_string(data, offset):
    length = 0
    for shift in range(0, 64, 7):
        if offset >= len(data):
            break
        byte = data[offset]
        offset += 1
        length |= (byte & 127) << shift
        if byte < 128:
            if length > MAX_METADATA_BYTES or offset + length > len(data):
                raise ValueError("Недопустимая длина строки метаданных Go.")
            return data[offset:offset + length], offset + length
    raise ValueError("Неполная длина строки метаданных Go.")


def read_go_buildinfo(binary):
    with binary.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start = data.find(BUILD_MAGIC)
        while start >= 0 and start % 16:
            start = data.find(BUILD_MAGIC, start + 1)
        if start < 0 or start + 32 > len(data) or not data[start + 15] & 2:
            raise ValueError("В файле нет поддерживаемого встроенного блока метаданных Go.")
        toolchain, offset = read_inline_string(data, start + 32)
        module_data, _ = read_inline_string(data, offset)

    if not toolchain.startswith(b"go") or len(module_data) < 33 or module_data[-17] != 10:
        raise ValueError("Некорректные метаданные сборки Go.")
    version = toolchain[2:].decode("ascii")
    if not VERSION.fullmatch(version):
        raise ValueError("Нераспознанная версия среды сборки Go.")
    lines = module_data[16:-16].decode("utf-8").splitlines()
    if "path\tgithub.com/ollama/ollama" not in lines:
        raise ValueError("Метаданные не относятся к исполняемому файлу Ollama.")
    if any(line.startswith("=>\t") for line in lines):
        raise ValueError("Сборка содержит замены Go-модулей. Требуется отдельная идентификация версий.")

    modules = []
    for line in lines:
        if line.startswith("dep\t"):
            fields = line.split("\t")
            if len(fields) < 3 or not VERSION.fullmatch(fields[2].removeprefix("v")):
                raise ValueError("Нераспознанная версия зависимости Go.")
            modules.append((fields[1], fields[2].removeprefix("v")))
    if not modules:
        raise ValueError("В метаданных не обнаружены зависимости Go.")
    return version, modules


def check_osv(toolchain, modules):
    packages = [*modules, ("stdlib", toolchain), CONTROL]
    queries = [{"package": {"ecosystem": "Go", "name": name}, "version": version} for name, version in packages]
    request = Request(OSV_QUERY_BATCH, data=json.dumps({"queries": queries}).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirects()).open(request, timeout=30) as response:
        contents = response.read(MAX_METADATA_BYTES + 1)
    if len(contents) > MAX_METADATA_BYTES:
        raise ValueError("Метаданные OSV превышают допустимый размер.")
    results = json.loads(contents)["results"]
    if len(results) != len(packages) or any(row.get("next_page_token") for row in results):
        raise ValueError("OSV вернула неполный пакет результатов.")
    control_ids = {item["id"] for item in results[-1].get("vulns", [])}
    if "GO-2020-0019" not in control_ids:
        raise ValueError("OSV не вернула известную запись для положительного контроля.")
    matches = [
        {"module": name, "version": version, "ids": [item["id"] for item in result["vulns"]]}
        for (name, version), result in zip(packages[:-1], results[:-1], strict=True)
        if result.get("vulns")
    ]
    return {
        "go_version": toolchain,
        "go_modules_checked": len(modules),
        "stdlib_checked": True,
        "positive_control_observed": True,
        "version_matches": matches,
    }


def main():
    parser = argparse.ArgumentParser(description="Сверка Go-зависимостей Ollama с OSV")
    app_data = os.getenv("LOCALAPPDATA")
    default = Path(app_data) / "Programs" / "Ollama" / "ollama.exe" if app_data else None
    parser.add_argument("--binary", type=Path, default=default, required=default is None)
    args = parser.parse_args()
    try:
        toolchain, modules = read_go_buildinfo(args.binary)
        report = check_osv(toolchain, modules)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Сверка Go-зависимостей не завершена: {error}\n")
    print(json.dumps(report, indent=2))
    if report["version_matches"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
