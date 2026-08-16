from __future__ import annotations

import subprocess
from pathlib import Path

import imageio_ffmpeg


def ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def extract_audio(video_path: Path, wav_path: Path) -> Path:
    """Extract 16 kHz mono WAV audio for speech recognition."""
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_exe(),
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"从视频提取音频失败。\n{detail[-800:]}")
    if not wav_path.exists() or wav_path.stat().st_size == 0:
        raise RuntimeError("视频里没有可用音轨，无法生成字幕。")
    return wav_path
