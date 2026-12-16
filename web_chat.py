"""Локальный веб-интерфейс для разговорного чата."""
import json
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bot import ChatSession, MAX_QUESTION_CHARS, ROLES
from semantic_router import THRESHOLD, MARGIN


class ChatHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_data(self, status, data, mime="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        files = {"/": ("index.html", "text/html"), "/chat.js": ("chat.js", "text/javascript")}
        if self.headers.get("Host") != self.server.host or self.path not in files:
            return self.send_data(404, {})
        name, mime = files[self.path]
        self.send_data(200, Path(__file__).with_name(name).read_bytes(), mime)

    def do_POST(self):
        if (self.path != "/chat" or self.headers.get("Host") != self.server.host
                or self.headers.get("Origin") != "http://" + self.server.host
                or self.headers.get_content_type() != "application/json"):
            return self.send_data(403, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            question, role, token = data["question"], data["role"], data.get("session")
            if role not in ROLES or not isinstance(question, str) or not 0 < len(question.strip()) <= MAX_QUESTION_CHARS:
                raise ValueError
            if token is not None and not isinstance(token, str):
                raise ValueError
            question.encode("utf-8")
            debug = data.get("debug") is True
            threshold = data.get("threshold", THRESHOLD) if debug else THRESHOLD
            margin = data.get("margin", MARGIN) if debug else MARGIN
            if any(type(v) not in (int, float) or not 0 <= v <= 1 for v in (threshold, margin)):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.send_data(400, {"error": "Проверь роль и длину вопроса."})

        with self.server.lock:
            sessions = self.server.sessions
            now = time.monotonic()
            for key, (timestamp, _) in list(sessions.items()):
                if now - timestamp > 1800:
                    del sessions[key]
            if token not in sessions or sessions[token][1].role != role:
                token = secrets.token_urlsafe(32)
                session = ChatSession(role)
            else:
                session = sessions.pop(token)[1]
            try:
                result = session.reply(question, debug=debug, threshold=threshold, margin=margin)
            except (OSError, ValueError, KeyError, TypeError):
                return self.send_data(503, {"error": "Не удалось получить ответ. Проверь запуск Ollama, модели и справочник."})
            if len(sessions) >= 16:
                del sessions[next(iter(sessions))]
            sessions[token] = (time.monotonic(), session)
        self.send_data(200, {**result, "session": token})


def main():
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 0
    with ThreadingHTTPServer(("127.0.0.1", port), ChatHandler) as server:
        server.host = f"127.0.0.1:{server.server_port}"
        server.sessions = {}
        server.lock = threading.Lock()
        url = f"http://{server.host}/"
        print(f"Чат запущен — {url}\nДля остановки нажмите Ctrl+C.", flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
