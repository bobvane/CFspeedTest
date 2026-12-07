from __future__ import annotations

import hmac
import json
import logging
import mimetypes
import socket
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

INDEX_HTML = Path(__file__).resolve().parent / "static" / "index.html"


class CfipServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], service: Any) -> None:
        self.service = service
        super().__init__(address, CfipHandler)


class CfipHandler(BaseHTTPRequestHandler):
    server: CfipServer
    server_version = "cfip-nas/0.1"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------- HTTP 方法

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        service = self.server.service

        if path in ("/", "/index.html"):
            self._send_file(INDEX_HTML, "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            self._send_bytes(b"", "image/x-icon", HTTPStatus.NO_CONTENT)
        elif path == "/api/health":
            self._send_json({"ok": True, "status": service.get_status().get("status")})
        elif path == "/api/status":
            self._send_json(service.get_status())
        elif path == "/api/latest":
            latest = service.get_latest()
            self._send_json(latest or {"ok": False, "error": "暂无测速结果"})
        elif path == "/api/history":
            self._send_json({"items": service.get_history()})
        elif path == "/api/log":
            self._send_json({"lines": service.get_log_lines()})
        elif path.startswith("/files/"):
            self._serve_latest_file(path[len("/files/") :], query)
        else:
            self._send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        self._discard_body()
        if parsed.path != "/api/scan":
            self._send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        service = self.server.service
        token = service.cfg["web"]["token"]
        if token:
            supplied = self.headers.get("X-Token", "").strip()
            if not supplied:
                query = urllib.parse.parse_qs(parsed.query)
                supplied = (query.get("token") or [""])[0].strip()
            if not hmac.compare_digest(token, supplied):
                self._send_json({"ok": False, "error": "invalid token"}, HTTPStatus.FORBIDDEN)
                return
        if service.request_scan("manual"):
            self._send_json({"ok": True, "queued": True}, HTTPStatus.ACCEPTED)
        else:
            self._send_json(
                {"ok": False, "error": "已有测速任务在运行或排队中"}, HTTPStatus.CONFLICT
            )

    # ------------------------------------------------------------- 响应工具

    def _serve_latest_file(self, name: str, query: dict[str, list[str]]) -> None:
        name = urllib.parse.unquote(name)
        if not name or Path(name).name != name:
            self._send_json({"ok": False, "error": "invalid file name"}, HTTPStatus.BAD_REQUEST)
            return
        path = self.server.service.data_dir / "latest" / name
        if not path.is_file():
            self._send_json({"ok": False, "error": "file not found"}, HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or name.endswith((".csv", ".json", ".log", ".txt")):
            content_type += "; charset=utf-8"
        download = (query.get("download") or ["0"])[0] in ("1", "true", "yes")
        extra = {}
        if download:
            extra["Content-Disposition"] = f'attachment; filename="{name}"'
        self._send_file(path, content_type, extra)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _send_file(
        self,
        path: Path,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
        status: int = HTTPStatus.OK,
    ) -> None:
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self._send_json({"ok": False, "error": "file not found"}, HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(body, content_type, status, extra_headers)

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _discard_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            self.rfile.read(min(length, 1_048_576))

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)


def create_server(service: Any) -> CfipServer:
    host = str(service.cfg["web"]["host"])
    port = int(service.cfg["web"]["port"])
    family = socket.AF_INET6 if ":" in host else socket.AF_INET

    class BoundServer(CfipServer):
        address_family = family

    httpd = BoundServer((host, port), service)
    log.info("Web 控制台已启动：http://%s:%s", host, port)
    return httpd
