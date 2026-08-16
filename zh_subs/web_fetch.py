from __future__ import annotations

import threading
from urllib.parse import urlparse

from .httpapp import JsonHandler, reveal_in_finder, serve
from .m3u8 import discover_streams, download_hls, looks_like_m3u8, public_candidates
from .paths import DOWNLOAD_DIR

HOST = "127.0.0.1"
PORT = 8766

_fetch_lock = threading.Lock()
_EMPTY_FETCH = {
    "status": "idle",
    "progress": 0.0,
    "desc": "可贴网页链接或直接贴 m3u8。",
    "page_url": "",
    "title": "",
    "candidates": [],
    "video_path": "",
    "error": "",
}
_fetch = dict(_EMPTY_FETCH)
_fetch_candidates: list[dict] = []
_fetch_cancel = threading.Event()
_fetch_proc: dict = {"proc": None}


def _set_fetch(**kwargs) -> None:
    with _fetch_lock:
        _fetch.update(kwargs)


def _read_fetch() -> dict:
    with _fetch_lock:
        return dict(_fetch)


def _reset_fetch(**kwargs) -> None:
    with _fetch_lock:
        _fetch.clear()
        _fetch.update(_EMPTY_FETCH)
        _fetch.update(kwargs)


def _stop_fetch_proc() -> None:
    proc = _fetch_proc.get("proc")
    if proc and proc.poll() is None:
        proc.kill()
    _fetch_proc["proc"] = None


def start_discover(page_url: str) -> None:
    current = _read_fetch()
    if current["status"] in {"discovering", "downloading"}:
        raise RuntimeError("正在抓取或下载，请稍等或先取消。")

    _fetch_cancel.clear()
    _reset_fetch(status="discovering", desc="开始抓取 m3u8…", page_url=page_url, progress=0.08)
    global _fetch_candidates
    _fetch_candidates = []

    def run() -> None:
        global _fetch_candidates

        def progress(desc: str) -> None:
            _set_fetch(desc=desc, progress=min((_read_fetch().get("progress") or 0.1) + 0.05, 0.85))

        try:
            result = discover_streams(page_url, cancel=_fetch_cancel, progress=progress)
            if _fetch_cancel.is_set():
                _reset_fetch(status="idle", desc="已取消。")
                return
            _fetch_candidates = result["candidates"]
            _set_fetch(
                status="ready",
                progress=1.0,
                desc=f"找到 {len(_fetch_candidates)} 条流，选一条下载。",
                title=result.get("title") or "",
                page_url=result.get("page_url") or page_url,
                candidates=public_candidates(_fetch_candidates),
                error="",
            )
        except Exception as exc:  # noqa: BLE001
            if _fetch_cancel.is_set():
                _reset_fetch(status="idle", desc="已取消。")
                return
            _set_fetch(status="error", desc=f"抓取失败：{exc}", error=str(exc))

    threading.Thread(target=run, daemon=True).start()


def start_download(stream_url: str) -> None:
    current = _read_fetch()
    if current["status"] in {"discovering", "downloading"}:
        raise RuntimeError("正在抓取或下载，请稍等或先取消。")

    chosen = next((item for item in _fetch_candidates if item.get("url") == stream_url), None)
    if chosen is None and looks_like_m3u8(stream_url):
        chosen = {
            "url": stream_url,
            "headers": {"Referer": current.get("page_url") or stream_url},
            "label": "m3u8",
            "live": False,
            "drm": False,
            "duration": None,
        }
    if chosen is None:
        raise RuntimeError("请先抓取，并选择一条 m3u8。")
    if chosen.get("drm"):
        raise RuntimeError("这条流有 DRM 加密，无法下载。")
    if chosen.get("live"):
        raise RuntimeError("这是直播流，目前只支持点播 m3u8。")

    _fetch_cancel.clear()
    _set_fetch(status="downloading", desc="开始下载…", progress=0.02, error="", video_path="")

    def run() -> None:
        def progress(value, desc: str = "") -> None:
            payload = {"desc": desc}
            if value is not None:
                payload["progress"] = value
            _set_fetch(**payload)

        try:
            dest = download_hls(
                chosen["url"],
                headers=chosen.get("headers"),
                title=current.get("title") or "video",
                duration=chosen.get("duration"),
                cancel=_fetch_cancel,
                progress=progress,
                proc_holder=_fetch_proc,
            )
            if _fetch_cancel.is_set():
                _set_fetch(status="ready", desc="已取消下载。", progress=0.0)
                return
            _set_fetch(
                status="done",
                progress=1.0,
                desc=f"已保存到 {dest}",
                video_path=str(dest),
                error="",
            )
        except Exception as exc:  # noqa: BLE001
            if _fetch_cancel.is_set():
                _set_fetch(status="ready", desc="已取消下载。", progress=0.0)
                return
            _set_fetch(status="error", desc=f"下载失败：{exc}", error=str(exc), progress=0.0)

    threading.Thread(target=run, daemon=True).start()


def cancel_fetch() -> None:
    _fetch_cancel.set()
    _stop_fetch_proc()
    current = _read_fetch()
    if current["status"] in {"discovering", "downloading"}:
        _set_fetch(desc="正在取消…")


class Handler(JsonHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/fetch/status":
            self._json(_read_fetch())
            return
        if path == "/":
            self.path = "/fetch.html"
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/fetch/discover":
                start_discover(self._read_json().get("url", ""))
                self._json({"ok": True})
                return
            if path == "/api/fetch/download":
                start_download(self._read_json().get("url", ""))
                self._json({"ok": True})
                return
            if path == "/api/fetch/cancel":
                cancel_fetch()
                self._json({"ok": True})
                return
            if path == "/api/fetch/reveal":
                job = _read_fetch()
                target = job.get("video_path") or str(DOWNLOAD_DIR)
                reveal_in_finder(target)
                self._json({"ok": True})
                return
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, status=400)
            return
        self._json({"error": "未知接口"}, status=404)


def run_fetch(host: str = HOST, port: int = PORT) -> None:
    serve(Handler, host, port, label="抓取 m3u8")


if __name__ == "__main__":
    run_fetch()
