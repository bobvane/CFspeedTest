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
        elif path == "/api/settings":
            self._send_json(service.get_settings())
        elif path.startswith("/flags/"):
            self._serve_static(path[len("/flags/") :])
        elif path.startswith("/files/"):
            self._serve_latest_file(path[len("/files/") :], query)
        else:
            self._send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        service = self.server.service
        allowed = (
            "/api/scan",
            "/api/scan/stop",
            "/api/settings",
            "/api/history/delete",
            "/api/history/clear",
        )
        if parsed.path not in allowed:
            self._discard_body()
            self._send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        if not self._token_ok(parsed):
            self._discard_body()
            self._send_json({"ok": False, "error": "invalid token"}, HTTPStatus.FORBIDDEN)
            return

        if parsed.path == "/api/settings":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            ok, error = service.update_settings(payload)
            if not ok:
                status = (
                    HTTPStatus.CONFLICT if error and "运行中" in error else HTTPStatus.BAD_REQUEST
                )
                self._send_json({"ok": False, "error": error}, status)
                return
            self._send_json(service.get_settings())
            return

        if parsed.path == "/api/history/delete":
            try:
                payload = self._read_json_body()
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            run_id = str(payload.get("run_id") or "")
            ok, error = service.delete_history(run_id)
            if not ok:
                status = (
                    HTTPStatus.CONFLICT
                    if error and "运行中" in error
                    else HTTPStatus.NOT_FOUND
                )
                self._send_json({"ok": False, "error": error}, status)
                return
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/history/clear":
            self._discard_body()
            ok, result = service.clear_history()
            if not ok:
                status = (
                    HTTPStatus.CONFLICT
                    if isinstance(result, str) and "运行中" in result
                    else HTTPStatus.BAD_REQUEST
                )
                self._send_json({"ok": False, "error": result}, status)
                return
            self._send_json({"ok": True, "removed": result})
            return

        if parsed.path == "/api/scan/stop":
            self._discard_body()
            ok, error = service.stop_scan()
            if not ok:
                self._send_json({"ok": False, "error": error}, HTTPStatus.CONFLICT)
                return
            self._send_json({"ok": True, "stopping": True}, HTTPStatus.ACCEPTED)
            return

        self._discard_body()
        if service.request_scan("manual"):
            self._send_json({"ok": True, "queued": True}, HTTPStatus.ACCEPTED)
        else:
            self._send_json(
                {"ok": False, "error": "已有测速任务在运行或排队中"}, HTTPStatus.CONFLICT
            )

    def _token_ok(self, parsed: urllib.parse.SplitResult) -> bool:
        token = self.server.service.cfg["web"]["token"]
        if not token:
            return True
        supplied = self.headers.get("X-Token", "").strip()
        if not supplied:
            query = urllib.parse.parse_qs(parsed.query)
            supplied = (query.get("token") or [""])[0].strip()
        return hmac.compare_digest(token, supplied)

    def _read_json_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 65_536:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("请求体不是有效 JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ------------------------------------------------------------- 响应工具

    def _serve_static(self, name: str) -> None:
        name = urllib.parse.unquote(name)
        if not name or Path(name).name != name or not name.endswith(".png"):
            self._send_json({"ok": False, "error": "invalid file name"}, HTTPStatus.BAD_REQUEST)
            return
        path = INDEX_HTML.parent / "flags" / name
        if not path.is_file():
            self._send_json({"ok": False, "error": "file not found"}, HTTPStatus.NOT_FOUND)
            return
        self._send_file(path, "image/png", cache_control="public, max-age=86400")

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
        cache_control: str = "no-store",
    ) -> None:
        try:
            body = path.read_bytes()
        except FileNotFoundError:
            self._send_json({"ok": False, "error": "file not found"}, HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(body, content_type, status, extra_headers, cache_control)

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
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
