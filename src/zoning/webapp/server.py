from __future__ import annotations

import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from zoning.db.session import get_session
from zoning.webapp.llm import synthesize_answer
from zoning.webapp.retrieval import get_app_stats, list_jurisdictions, run_query


APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
INDEX_PATH = STATIC_DIR / "index.html"
logger = logging.getLogger(__name__)


class ZoningAppHandler(BaseHTTPRequestHandler):
    server_version = "UtahZoningApp/0.1"

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            return self._send_file(INDEX_PATH, "text/html; charset=utf-8")
        if parsed.path == "/api/jurisdictions":
            with get_session() as session:
                return self._send_json({"items": list_jurisdictions(session)})
        if parsed.path == "/api/stats":
            with get_session() as session:
                return self._send_json(get_app_stats(session))
        if parsed.path.startswith("/static/"):
            target = STATIC_DIR / parsed.path.replace("/static/", "", 1)
            if target.exists() and target.is_file():
                return self._send_file(target, _content_type(target))
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path != "/api/query":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", "0") or "0"))
            payload = json.loads(body.decode("utf-8") or "{}")
            question = (payload.get("question") or "").strip()
            jurisdiction_slug = payload.get("jurisdiction_slug") or None
            use_llm = bool(payload.get("use_llm"))
            if not question:
                return self._send_json({"error": "question is required"}, status=HTTPStatus.BAD_REQUEST)
            with get_session() as session:
                result = run_query(session, question=question, jurisdiction_slug=jurisdiction_slug)
            if use_llm:
                try:
                    llm_answer = synthesize_answer(question, result)
                    if llm_answer:
                        result.answer_markdown = llm_answer
                        result.answer_mode = "llm"
                except Exception:
                    logger.exception("LLM synthesis failed; falling back to extractive answer.")
            return self._send_json(result.to_dict())
        except json.JSONDecodeError:
            return self._send_json({"error": "invalid JSON body"}, status=HTTPStatus.BAD_REQUEST)
        except Exception:
            logger.exception("Unhandled error in /api/query")
            return self._send_json({"error": "internal server error"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def log_message(self, format, *args):
        return

    def _send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str):
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(host: str = "127.0.0.1", port: int = 8787):
    httpd = ThreadingHTTPServer((host, port), ZoningAppHandler)
    print(f"Utah zoning app listening on http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main():
    serve()


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".css":
        return "text/css; charset=utf-8"
    if suffix == ".js":
        return "application/javascript; charset=utf-8"
    return "text/plain; charset=utf-8"


if __name__ == "__main__":
    main()
