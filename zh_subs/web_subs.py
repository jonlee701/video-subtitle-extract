from __future__ import annotations

import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from .asr import LANGUAGE_CHOICES, MODEL_CHOICES
from .httpapp import JsonHandler, pick_video_path, reveal_in_finder, serve
from .paths import DOWNLOAD_DIR, sanitize_name
from .pipeline import generate_chinese_srt

HOST = "127.0.0.1"
PORT = 8765
RULE = (
    "第一步只在本地听写，完成后可下载音频和原文 SRT。"
    "第二步不再走网页机器翻译：复制提示，发给 Cursor 对话里的我来译。"
)

_job_lock = threading.Lock()
_EMPTY_JOB = {
    "status": "idle",
    "step": 0,
    "progress": 0.0,
    "desc": "先选择视频，再开始。",
    "preview": "",
    "src_text": "",
    "audio_path": "",
    "src_srt_path": "",
    "srt_path": "",
    "error": "",
    "detected": "",
    "note": "",
    "cursor_prompt": "",
    "prompt_path": "",
    "rule": RULE,
}
_job = dict(_EMPTY_JOB)


def _set_job(**kwargs) -> None:
    with _job_lock:
        _job.update(kwargs)


def _read_job() -> dict:
    with _job_lock:
        return dict(_job)


def _reset_job(**kwargs) -> None:
    with _job_lock:
        _job.clear()
        _job.update(_EMPTY_JOB)
        _job.update(kwargs)


def save_uploaded_video(handler: JsonHandler) -> Path:
    raw_name = handler.headers.get("X-Filename") or "video"
    try:
        raw_name = unquote(raw_name)
    except Exception:  # noqa: BLE001
        pass
    original = Path(raw_name).name or "video"
    stem = sanitize_name(Path(original).stem)
    suffix = Path(original).suffix or ".mp4"
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = DOWNLOAD_DIR / f"{stem}{suffix}"
    if dest.exists():
        dest = DOWNLOAD_DIR / f"{stem}-{time.strftime('%Y%m%d-%H%M%S')}{suffix}"
    remaining = int(handler.headers.get("Content-Length") or 0)
    if remaining <= 0:
        raise RuntimeError("没有收到文件。")
    with dest.open("wb") as fh:
        while remaining > 0:
            chunk = handler.rfile.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            fh.write(chunk)
            remaining -= len(chunk)
    if dest.stat().st_size <= 0:
        dest.unlink(missing_ok=True)
        raise RuntimeError("保存失败，文件是空的。")
    return dest


def start_job(video_path: str, language_label: str, model_size: str) -> None:
    current = _read_job()
    if current["status"] == "running":
        raise RuntimeError("正在处理上一个视频，请稍等。")

    video = Path(video_path).expanduser()
    if not video.exists():
        raise FileNotFoundError(f"找不到视频：{video}")

    language = LANGUAGE_CHOICES.get(language_label)
    _reset_job(status="running", step=1, progress=0.02, desc="第一步开始…")

    def run() -> None:
        def progress(value: float, desc: str = "", **extra) -> None:
            payload = {"progress": value, "desc": desc}
            payload.update(extra)
            _set_job(**payload)

        def on_step1(audio_path, src_srt_path, src_text, detected) -> None:
            preview = Path(src_srt_path).read_text(encoding="utf-8")
            _set_job(
                step=1,
                audio_path=str(audio_path),
                src_srt_path=str(src_srt_path),
                src_text=src_text,
                preview=preview[:8000] + ("\n…" if len(preview) > 8000 else ""),
                detected=detected,
                desc="第一步完成：音频和原文 SRT 已可下载。",
                progress=0.90,
            )

        try:
            result = generate_chinese_srt(
                video,
                language=language,
                model_size=model_size,
                progress=progress,
                on_step1=on_step1,
            )
            src_path = result["src_srt_path"]
            preview = src_path.read_text(encoding="utf-8")
            zh_path = result.get("zh_srt_path")
            zh_exists = bool(zh_path) and Path(zh_path).is_file()
            _set_job(
                status="done",
                step=2,
                progress=1.0,
                desc=result["note"],
                note=result["note"],
                preview=preview[:8000] + ("\n…" if len(preview) > 8000 else ""),
                srt_path=str(zh_path) if zh_exists else "",
                audio_path=str(result["audio_path"]),
                src_srt_path=str(src_path),
                src_text=result["src_text"],
                detected=result["detected"],
                cursor_prompt=result.get("cursor_prompt") or "",
                prompt_path=str(result.get("prompt_path") or ""),
                error="",
            )
        except Exception as exc:  # noqa: BLE001
            _set_job(status="error", desc=f"出错了：{exc}", error=str(exc))

    threading.Thread(target=run, daemon=True).start()


class Handler(JsonHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/options":
            self._json({"languages": list(LANGUAGE_CHOICES.keys()), "models": MODEL_CHOICES, "rule": RULE})
            return
        if path == "/api/status":
            self._json(_read_job())
            return
        job = _read_job()
        files = {
            "/api/download/audio": "audio_path",
            "/api/download/src-srt": "src_srt_path",
            "/api/download/zh-srt": "srt_path",
            "/api/download/prompt": "prompt_path",
        }
        if path in files:
            raw = job.get(files[path]) or ""
            self._send_path(Path(raw) if raw else Path())
            return
        if path == "/":
            self.path = "/subs.html"
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/pick":
                self._json({"path": pick_video_path()})
                return
            if path == "/api/upload":
                dest = save_uploaded_video(self)
                self._json({"path": str(dest)})
                return
            if path == "/api/start":
                data = self._read_json()
                start_job(data.get("path", ""), data.get("language", "自动检测"), data.get("model", "small"))
                self._json({"ok": True})
                return
            if path == "/api/reveal":
                job = _read_job()
                target = job.get("src_srt_path") or job.get("srt_path")
                if target:
                    reveal_in_finder(target)
                self._json({"ok": True})
                return
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, status=400)
            return
        self._json({"error": "未知接口"}, status=404)


def run_subs(host: str = HOST, port: int = PORT) -> None:
    serve(Handler, host, port, label="字幕听写")


if __name__ == "__main__":
    run_subs()
