"""Проверка локального режима в отдельном временном экземпляре Ollama."""

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

import bot
from check_model_files import MANIFEST_PATH, read_manifest, verify_model_files
from check_ollama_logs import check_log


STARTUP_LOG_LIMIT = 128 * 1024


def copy_pinned_model(source, destination):
    verify_model_files(source)
    original = read_manifest(source / MANIFEST_PATH)
    if hashlib.sha256(original).hexdigest() != bot.MODEL_DIGEST:
        original = read_manifest(source / "blobs" / f"sha256-{bot.MODEL_DIGEST}")
    if hashlib.sha256(original).hexdigest() != bot.MODEL_DIGEST:
        raise ValueError("Исходный манифест изменился во время подготовки.")

    manifest = json.loads(original)
    blobs = destination / "blobs"
    blobs.mkdir(parents=True)
    for entry in [manifest["config"], *manifest["layers"]]:
        name = entry["digest"].replace(":", "-", 1)
        shutil.copyfile(source / "blobs" / name, blobs / name)
    target_manifest = destination / MANIFEST_PATH
    target_manifest.parent.mkdir(parents=True)
    target_manifest.write_bytes(original)
    return verify_model_files(destination)


def wait_for_startup(process, log_file, address):
    listening = f"Listening on {address}".encode("ascii")
    deadline = time.monotonic() + 20
    while process.poll() is None and time.monotonic() < deadline:
        with log_file.open("rb") as stream:
            startup = stream.read(STARTUP_LOG_LIMIT)
        if listening in startup and b"Ollama cloud disabled: true" in startup:
            return
        time.sleep(0.1)
    raise ValueError("Временная Ollama не подтвердила запуск в локальном режиме.")


def stop_instance(process):
    if process.poll() is None:
        if os.name == "nt":
            # Завершаем только созданный экземпляр и его дочерние процессы.
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
                timeout=10,
            )
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def wait_for_model_unload(address, wait_seconds=5):
    opener = build_opener(ProxyHandler({}), bot.NoRedirects())
    request = Request(f"http://{address}/api/ps")
    deadline = time.monotonic() + wait_seconds
    while True:
        state = bot.read_ollama_json(opener, request)
        if not isinstance(state, dict) or not isinstance(state.get("models"), list):
            raise ValueError("Ollama не вернула список загруженных моделей.")
        if not state["models"]:
            return
        if time.monotonic() >= deadline:
            raise ValueError("После запроса в изолированной Ollama осталась загруженная модель.")
        time.sleep(0.1)


def check_local_mode(models_dir):
    executable = shutil.which("ollama")
    if executable is None:
        raise ValueError("Исполняемый файл Ollama отсутствует в PATH.")

    with TemporaryDirectory(prefix="rag-ollama-local-") as directory:
        root = Path(directory).resolve()
        temporary_models = root / "models"
        count, _ = copy_pinned_model(models_dir, temporary_models)
        temporary_cache = root / "kv-cache"
        temporary_cache.mkdir()
        with socket.socket() as reserved_port:
            reserved_port.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{reserved_port.getsockname()[1]}"

        log_file = root / "ollama.log"
        env = {
            **os.environ,
            "OLLAMA_HOST": address,
            "OLLAMA_MODELS": str(temporary_models),
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_NOPRUNE": "1",
            "OLLAMA_KEEP_ALIVE": "0",
            "OLLAMA_KV_CACHE_DIR": str(temporary_cache),
            "OLLAMA_KV_CACHE_SIZE": "0",
            "OLLAMA_DEBUG": "0",
        }
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with log_file.open("wb") as stream:
            process = subprocess.Popen(
                [executable, "serve"], env=env, stdin=subprocess.DEVNULL,
                stdout=stream, stderr=subprocess.STDOUT, creationflags=creation_flags,
            )
            try:
                wait_for_startup(process, log_file, address)
                with patch.object(bot, "OLLAMA_BASE_URL", f"http://{address}"):
                    report = check_log(log_file)
                wait_for_model_unload(address)
                if process.poll() is not None:
                    raise ValueError("Временная Ollama остановилась до конца проверки.")
            finally:
                stop_instance(process)
        return {
            "temporary_cloud_disabled": True,
            "temporary_listener": address,
            "model_files_verified": count,
            "models_listed_after_request": 0,
            "files_in_temporary_kv_cache": sum(path.is_file() for path in temporary_cache.rglob("*")),
            **report,
        }


def main():
    parser = argparse.ArgumentParser(description="Сквозная проверка локального режима Ollama")
    default_root = os.getenv("OLLAMA_MODELS") or Path.home() / ".ollama" / "models"
    parser.add_argument("--models-dir", type=Path, default=Path(default_root))
    args = parser.parse_args()
    try:
        report = check_local_mode(args.models_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Проверка локального режима не завершена: {error}\n")
    print(json.dumps(report, indent=2))
    if any(report["marker_hits"].values()) or report["files_in_temporary_kv_cache"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
