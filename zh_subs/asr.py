from __future__ import annotations

import os
import subprocess
from pathlib import Path

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

from faster_whisper import WhisperModel

from .srt import Cue

_MODEL_CACHE: dict[str, WhisperModel] = {}

LANGUAGE_CHOICES = {
    "自动检测": None,
    "英语": "en",
    "日语": "ja",
    "韩语": "ko",
    "法语": "fr",
    "德语": "de",
    "西班牙语": "es",
    "俄语": "ru",
    "葡萄牙语": "pt",
    "意大利语": "it",
    "阿拉伯语": "ar",
    "印地语": "hi",
    "泰语": "th",
    "越南语": "vi",
    "中文": "zh",
}

MODEL_CHOICES = ["tiny", "base", "small", "medium"]
MODEL_REPOS = {name: f"Systran/faster-whisper-{name}" for name in MODEL_CHOICES}
MODEL_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
MIRROR = os.environ.get("HF_ENDPOINT", "https://hf-mirror.com").rstrip("/")


def model_dir(size: str) -> Path:
    return MODELS_DIR / f"faster-whisper-{size}"


def model_ready(size: str) -> bool:
    folder = model_dir(size)
    return all((folder / name).exists() and (folder / name).stat().st_size > 0 for name in MODEL_FILES)


def download_model(size: str, progress=None) -> Path:
    if size not in MODEL_REPOS:
        raise ValueError(f"不支持的模型：{size}")
    folder = model_dir(size)
    folder.mkdir(parents=True, exist_ok=True)
    repo = MODEL_REPOS[size]
    missing = [name for name in MODEL_FILES if not (folder / name).exists() or (folder / name).stat().st_size == 0]
    total = max(len(missing), 1)

    for i, name in enumerate(missing):
        dest = folder / name
        part = dest.with_suffix(dest.suffix + ".part")
        url = f"{MIRROR}/{repo}/resolve/main/{name}"
        if progress:
            progress(0.02 + (i / total) * 0.08, desc=f"正在下载语音模型 {name}…")
        result = subprocess.run(
            ["curl", "-L", "--fail", "--retry", "3", "--retry-delay", "2", "-o", str(part), url],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(f"下载语音模型失败：{name}\n{detail[-500:]}")
        part.replace(dest)

    if not model_ready(size):
        raise RuntimeError("语音模型文件不完整，请再试一次。")
    return folder


def load_model(size: str = "small", progress=None) -> WhisperModel:
    if size not in _MODEL_CACHE:
        folder = download_model(size, progress=progress) if not model_ready(size) else model_dir(size)
        if progress:
            progress(0.1, desc="正在加载语音模型…")
        _MODEL_CACHE[size] = WhisperModel(str(folder), device="cpu", compute_type="int8")
    return _MODEL_CACHE[size]


def _audio_duration(path: Path) -> float:
    import wave

    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate() or 16000
        return wf.getnframes() / float(rate)


def _fmt_hms(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def transcribe(
    audio_path: Path,
    language: str | None = None,
    model_size: str = "small",
    progress=None,
) -> tuple[list[Cue], str]:
    model = load_model(model_size, progress=progress)
    duration = _audio_duration(audio_path)
    if progress:
        progress(0.0, desc=f"正在识别语音… 全长 {_fmt_hms(duration)}")

    segments, info = model.transcribe(
        str(audio_path),
        language=language,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        beam_size=5,
        condition_on_previous_text=False,
    )

    cues: list[Cue] = []
    for segment in segments:
        text = (segment.text or "").strip()
        if not text:
            continue
        cues.append(Cue(start=float(segment.start), end=float(segment.end), text=text))
        if progress:
            heard = float(segment.end)
            frac = min(heard / duration, 0.99) if duration else 0.0
            progress(
                frac,
                desc=f"已识别 {len(cues)} 句 · 听到 {_fmt_hms(heard)} / {_fmt_hms(duration)}",
            )

    detected = language or getattr(info, "language", None) or "unknown"
    if not cues:
        raise RuntimeError("没有识别到语音内容，请确认视频里有人说话、声音足够清楚。")
    return cues, detected
