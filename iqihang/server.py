import json
import os
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .config import ROOT
from .desktop import pick_directory
from .manager import Manager

HTML_PATH = ROOT / "webui.html"
FOLDER_DIALOG_LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, manager, **kwargs):
        self.manager = manager
        super().__init__(*args, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length < 0:
            raise ValueError("Content-Length 无效")
        if not length:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as exc:
            raise ValueError("请求内容必须是 JSON 对象") from exc
        if not isinstance(data, dict):
            raise ValueError("请求内容必须是 JSON 对象")
        return data

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                body = HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/config":
                self._send(200, self.manager.public_config())
            elif path == "/api/courses":
                self._send(200, self.manager.load_courses(force=qs.get("force", ["0"])[0] == "1"))
            elif path == "/api/status":
                self._send(200, self.manager.status(int(qs.get("since", ["0"])[0])))
            elif path == "/api/files":
                self._send(200, {"files": self.manager.files()})
            else:
                self._send(404, {"error": "not found"})
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:
            self._send(500, {"error": str(exc)})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path in ("/api/config", "/api/pick_directory") and not self._is_local_json():
                self._send(403, {"error": "请从本地控制台执行此操作"})
                return
            data = self._body()
            if path == "/api/config":
                self._send(200, self.manager.update_config(data))
            elif path == "/api/start":
                ok, msg = self.manager.start(
                    int(data.get("course_index", 0)),
                    data.get("seqs", []),
                    data.get("threads"),
                    data.get("concurrent"),
                    data.get("course_id"),
                )
                self._send(200 if ok else 409, {"ok": ok, "message": msg})
            elif path == "/api/pause":
                ok, msg = self.manager.pause()
                self._send(200, {"ok": ok, "message": msg})
            elif path == "/api/resume":
                ok, msg = self.manager.resume()
                self._send(200, {"ok": ok, "message": msg})
            elif path in ("/api/cancel", "/api/stop"):
                ok, msg = self.manager.cancel()
                self._send(200, {"ok": ok, "message": msg})
            elif path == "/api/open_dir":
                os.startfile(str(self.manager.out_dir()))
                self._send(200, {"ok": True})
            elif path == "/api/pick_directory":
                self._pick_directory(data)
            elif path == "/api/refresh":
                self._send(200, self.manager.load_courses(force=True))
            else:
                self._send(404, {"error": "not found"})
        except (TypeError, ValueError) as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:
            self._send(500, {"error": str(exc)})

    def _is_local_json(self):
        host = self.headers.get("Host")
        port = self.server.server_port
        origin = self.headers.get("Origin")
        return (
            host in (f"127.0.0.1:{port}", f"localhost:{port}")
            and origin in (None, f"http://{host}")
            and self.headers.get_content_type() == "application/json"
        )

    def _pick_directory(self, data):
        initial_dir = data.get("initial_dir", "")
        if not isinstance(initial_dir, str) or "\0" in initial_dir:
            raise ValueError("目录格式无效")
        if not FOLDER_DIALOG_LOCK.acquire(blocking=False):
            self._send(409, {"error": "文件夹选择窗口已打开"})
            return
        try:
            selected = pick_directory(initial_dir or str(self.manager.out_dir()))
        finally:
            FOLDER_DIALOG_LOCK.release()
        self._send(200, {"path": selected})


def main():
    port = int(os.environ.get("IQIHANG_WEB_PORT", "8765"))
    manager = Manager()
    handler = partial(Handler, manager=manager)
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"爱启航下载控制台已启动：http://127.0.0.1:{server.server_port}")
        print("按 Ctrl+C 退出（退出前会自动请求停止下载）")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n正在停止下载任务...")
            manager.stop()
            if manager.thread and manager.thread.is_alive():
                manager.thread.join(timeout=15)
            print("已退出")
