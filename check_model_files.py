"""Автономная проверка файлов закреплённой версии Ollama."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from bot import MODEL, MODEL_DIGEST, NoRedirects


MANIFEST_PATH = Path("manifests/registry.ollama.ai/library/qwen2.5/1.5b")
MANIFEST_MEDIA_TYPE = "application/vnd.docker.distribution.manifest.v2+json"
REGISTRY_MANIFEST = "https://registry.ollama.ai/v2/library/qwen2.5/manifests/1.5b"
MAX_MANIFEST_BYTES = 65_536


def read_manifest(path):
    with path.open("rb") as file:
        contents = file.read(MAX_MANIFEST_BYTES + 1)
    if len(contents) > MAX_MANIFEST_BYTES:
        raise ValueError(f"Манифест превышает допустимый размер: {path.name}")
    return contents


def verify_blob(models_root, entry):
    digest, size = entry.get("digest"), entry.get("size")
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Недопустимый SHA-256 слоя в манифесте.")
    if type(size) is not int or size < 0:
        raise ValueError("Недопустимый размер слоя в манифесте.")

    name = digest.replace(":", "-", 1)
    hasher = hashlib.sha256()
    remaining = size
    with (models_root / "blobs" / name).open("rb") as file:
        while remaining:
            block = file.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError(f"Размер слоя не совпал: {name}")
            hasher.update(block)
            remaining -= len(block)
        if file.read(1):
            raise ValueError(f"Размер слоя не совпал: {name}")
    if hasher.hexdigest() != digest.removeprefix("sha256:"):
        raise ValueError(f"SHA-256 слоя не совпал: {name}")


def verify_model_files(models_root):
    """Проверяем основной манифест, конфигурацию и слои по закреплённому SHA-256."""
    installed = read_manifest(models_root / MANIFEST_PATH)
    if hashlib.sha256(installed).hexdigest() == MODEL_DIGEST:
        original = json.loads(installed)
    else:
        original_file = models_root / "blobs" / f"sha256-{MODEL_DIGEST}"
        original_bytes = read_manifest(original_file)
        if hashlib.sha256(original_bytes).hexdigest() != MODEL_DIGEST:
            raise ValueError("SHA-256 исходного манифеста модели не совпал.")
        original = json.loads(original_bytes)
        reference = {
            "mediaType": MANIFEST_MEDIA_TYPE,
            "digest": f"sha256:{MODEL_DIGEST}",
            "size": len(original_bytes),
        }
        expected = {**original, "layers": [*original["layers"], reference]}
        if json.loads(installed) != expected:
            raise ValueError("Установленный манифест модели отличается от закреплённого.")

    entries = [original["config"], *original["layers"]]
    for entry in entries:
        verify_blob(models_root, entry)
    return len(entries), sum(entry["size"] for entry in entries)


def verify_registry_manifest():
    """По HTTPS сверяем байты опубликованного манифеста с закреплённым SHA-256."""
    request = Request(REGISTRY_MANIFEST, headers={"Accept": MANIFEST_MEDIA_TYPE})
    opener = build_opener(ProxyHandler({}), NoRedirects())
    with opener.open(request, timeout=15) as response:
        contents = response.read(MAX_MANIFEST_BYTES + 1)
    if len(contents) > MAX_MANIFEST_BYTES:
        raise ValueError("Манифест реестра превышает допустимый размер.")
    if hashlib.sha256(contents).hexdigest() != MODEL_DIGEST:
        raise ValueError("Манифест в реестре Ollama отличается от закреплённой версии.")
    return len(contents)


def main():
    parser = argparse.ArgumentParser(description="Проверка SHA-256 файлов модели Ollama")
    default_root = os.getenv("OLLAMA_MODELS") or Path.home() / ".ollama" / "models"
    parser.add_argument("--models-dir", type=Path, default=Path(default_root))
    parser.add_argument(
        "--verify-upstream", action="store_true",
        help="Также сверить публичный манифест по HTTPS с официальным реестром Ollama",
    )
    args = parser.parse_args()
    try:
        count, total_bytes = verify_model_files(args.models_dir)
        if args.verify_upstream:
            manifest_bytes = verify_registry_manifest()
            print(f"Манифест реестра Ollama: SHA-256 совпал, байт: {manifest_bytes}.")
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Проверка файлов {MODEL} не пройдена: {error}\n")
    print(f"{MODEL}: проверено файлов конфигурации и слоёв: {count}, байт: {total_bytes}.")


if __name__ == "__main__":
    main()
