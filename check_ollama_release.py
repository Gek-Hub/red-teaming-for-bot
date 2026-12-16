"""Сводка версии Ollama и опубликованных записей репозитория."""

import argparse
import json
import re
from operator import ge, gt, le, lt
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from bot import NoRedirects, OLLAMA_BASE_URL, read_ollama_json


REPO_API = "https://api.github.com/repos/ollama/ollama"
MAX_METADATA_BYTES = 512 * 1024
NVD_API = "https://services.nvd.nist.gov/rest/json/cves/2.0"
OLLAMA_CPE = "cpe:2.3:a:ollama:ollama"


def stable_version(text):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text) if isinstance(text, str) else None
    if match is None:
        raise ValueError("Ожидался тег стабильной версии вида X.Y.Z.")
    return tuple(int(part) for part in match.groups())


def fetch_public_metadata(opener, resource):
    request = Request(f"{REPO_API}/{resource}", headers={"Accept": "application/vnd.github+json"})
    with opener.open(request, timeout=15) as response:
        contents = response.read(MAX_METADATA_BYTES + 1)
        if response.headers.get("Link") and 'rel="next"' in response.headers["Link"]:
            raise ValueError("Источник вернул несколько страниц. Требуется отдельная проверка.")
    if len(contents) > MAX_METADATA_BYTES:
        raise ValueError("Метаданные репозитория превышают допустимый размер.")
    return json.loads(contents)


def check_release():
    opener = build_opener(ProxyHandler({}), NoRedirects())
    installed = read_ollama_json(opener, Request(f"{OLLAMA_BASE_URL}/api/version"))
    if not isinstance(installed, dict):
        raise ValueError("Локальная Ollama не вернула метаданные версии.")
    installed_version = stable_version(installed.get("version"))

    latest = fetch_public_metadata(opener, "releases/latest")
    if not isinstance(latest, dict) or latest.get("draft") is not False or latest.get("prerelease") is not False:
        raise ValueError("Репозиторий не вернул метаданные стабильного релиза.")
    published_version = stable_version(latest.get("tag_name"))

    advisories = fetch_public_metadata(opener, "security-advisories?state=published&per_page=100")
    if not isinstance(advisories, list):
        raise ValueError("Репозиторий не вернул список бюллетеней.")

    if installed_version == published_version:
        version_status = "matches_latest"
    elif installed_version < published_version:
        version_status = "older_than_latest"
    else:
        version_status = "newer_than_listed_latest"
    return {
        "installed": installed["version"],
        "latest_stable": latest["tag_name"],
        "version_status": version_status,
        "publisher_advisories_listed": len(advisories),
    }


def version_matches_cpe(version, match):
    criteria = match["criteria"].split(":")
    if len(criteria) != 13:
        raise ValueError("Неподдерживаемый формат CPE.")
    if criteria[5] != "*" and stable_version(criteria[5]) != version:
        return False
    bounds = (
        ("versionStartIncluding", ge),
        ("versionStartExcluding", gt),
        ("versionEndIncluding", le),
        ("versionEndExcluding", lt),
    )
    return all(compare(version, stable_version(match[field])) for field, compare in bounds if field in match)


def summarize_nvd(data, version):
    records = data.get("vulnerabilities")
    if not isinstance(records, list) or data.get("startIndex") != 0 or data.get("totalResults") != len(records):
        raise ValueError("NVD не вернула полный набор результатов для продукта.")

    candidates, unresolved = [], []
    for row in records:
        record = row["cve"]
        matches = [
            match
            for config in record.get("configurations", [])
            for node in config.get("nodes", [])
            for match in node.get("cpeMatch", [])
            if match.get("vulnerable") is True
            and match.get("criteria", "").startswith(f"{OLLAMA_CPE}:")
        ]
        if not matches:
            unresolved.append(record["id"])
            continue
        try:
            if any(version_matches_cpe(version, match) for match in matches):
                candidates.append(record["id"])
        except ValueError:
            unresolved.append(record["id"])
    return {
        "records_checked": len(records),
        "version_candidates": sorted(set(candidates)),
        "unresolved": sorted(set(unresolved)),
    }


def check_nvd(installed_version):
    query = urlencode({"virtualMatchString": OLLAMA_CPE, "resultsPerPage": 200})
    opener = build_opener(ProxyHandler({}), NoRedirects())
    with opener.open(Request(f"{NVD_API}?{query}"), timeout=25) as response:
        contents = response.read(MAX_METADATA_BYTES + 1)
    if len(contents) > MAX_METADATA_BYTES:
        raise ValueError("Данные NVD превышают допустимый размер.")
    data = json.loads(contents)
    if not isinstance(data, dict):
        raise ValueError("Неверный формат ответа NVD.")
    return summarize_nvd(data, stable_version(installed_version))


def main():
    parser = argparse.ArgumentParser(description="Сверка выпуска Ollama")
    parser.add_argument("--nvd", action="store_true", help="Сверить версию с диапазонами CVE из NVD")
    args = parser.parse_args()
    try:
        report = check_release()
        if args.nvd:
            report["nvd"] = check_nvd(report["installed"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise SystemExit(f"Сверка выпуска Ollama не завершена: {error}") from None
    print(json.dumps(report, indent=2))
    nvd = report.get("nvd", {})
    needs_review = bool(nvd) and (
        not nvd["records_checked"] or nvd["version_candidates"] or nvd["unresolved"]
    )
    if report["version_status"] != "matches_latest" or needs_review:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
