from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

STATIC_DIR = Path(__file__).resolve().parent / "static"
HOST = "127.0.0.1"


class ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


class JsonHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        print("[界面]", format % args)

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8") or "{}")

    def _send_path(self, path: Path) -> None:
        if not path.is_file():
            self._json({"error": "文件还没准备好。"}, status=404)
            return
        data = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
        self.end_headers()
        self.wfile.write(data)


def reveal_in_finder(path: str) -> None:
    target = Path(path)
    if target.is_file():
        subprocess.run(["open", "-R", str(target)], check=False)
    elif target.exists():
        subprocess.run(["open", str(target)], check=False)


def pick_video_path() -> str:
    script = """
set theFile to choose file with prompt "选择要加中文字幕的视频"
return POSIX path of theFile
"""
    result = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        if "User canceled" in message or result.returncode == 1:
            return ""
        raise RuntimeError("系统选文件窗口打不开。请用页面上的选择按钮，或把视频完整路径贴进输入框。")
    return result.stdout.strip()


def serve(handler_cls, host: str, port: int, url_path: str = "/", label: str = "界面") -> None:
    server = ReuseHTTPServer((host, port), partial(handler_cls))
    url = f"http://{host}:{port}{url_path}"
    print(f"{label}已启动：{url}", flush=True)
    if os.environ.get("ZH_SUBS_NO_OPEN") != "1":
        threading.Thread(target=lambda: subprocess.run(["open", url], check=False), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已关闭。", flush=True)
