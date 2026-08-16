from __future__ import annotations

from pathlib import Path

from .asr import transcribe
from .handoff import write_cursor_prompt
from .media import extract_audio
from .srt import Cue, cues_to_text, write_srt
from .translate import is_chinese, to_simplified


def default_zh_srt_path(video_path: Path) -> Path:
    return video_path.with_name(video_path.stem + ".zh.srt")


def default_src_srt_path(video_path: Path) -> Path:
    return video_path.with_name(video_path.stem + ".src.srt")


def default_audio_path(video_path: Path) -> Path:
    return video_path.with_name(video_path.stem + ".audio.wav")


def generate_chinese_srt(
    video_path: str | Path,
    output_path: str | Path | None = None,
    language: str | None = None,
    model_size: str = "small",
    progress=None,
    on_step1=None,
) -> dict:
    video = Path(video_path).expanduser().resolve()
    if not video.exists():
        raise FileNotFoundError(f"找不到视频文件：{video}")

    audio_path = default_audio_path(video)
    src_srt_path = default_src_srt_path(video)
    zh_srt_path = Path(output_path).expanduser() if output_path else default_zh_srt_path(video)

    def report(value: float, desc: str = "", **extra) -> None:
        if progress:
            progress(value, desc=desc, **extra)

    def on_asr_progress(value: float, desc: str = "", **extra) -> None:
        report(0.12 + min(max(value, 0.0), 1.0) * 0.83, desc, step=1, **extra)

    report(0.02, "第一步：正在提取音频…", step=1, backend="")
    extract_audio(video, audio_path)
    report(0.12, "第一步：音频已提取，开始识别…", step=1)
    cues, detected = transcribe(
        audio_path,
        language=language,
        model_size=model_size,
        progress=on_asr_progress,
    )
    write_srt(cues, src_srt_path)
    src_text = cues_to_text(cues)
    prompt_file, prompt = write_cursor_prompt(src_srt_path, detected)

    if on_step1:
        on_step1(
            audio_path=audio_path,
            src_srt_path=src_srt_path,
            src_text=src_text,
            detected=detected,
        )

    note = (
        "第一步已完成。第二步请把提示发给 Cursor，由对话里的我来译，不再走网页机器翻译。"
    )
    zh_ready = ""
    if is_chinese(detected):
        write_srt([Cue(c.start, c.end, to_simplified(c.text)) for c in cues], zh_srt_path)
        zh_ready = str(zh_srt_path)
        note = "源语言是中文，已在本地转成简体，不必再发给 Cursor。"

    report(
        1.0,
        note,
        step=2,
        backend="Cursor 对话",
        audio_path=str(audio_path),
        src_srt_path=str(src_srt_path),
        src_text=src_text,
        detected=detected,
        cursor_prompt=prompt,
        prompt_path=str(prompt_file),
        zh_srt_path=zh_ready,
    )
    return {
        "audio_path": audio_path,
        "src_srt_path": src_srt_path,
        "zh_srt_path": Path(zh_ready) if zh_ready else zh_srt_path,
        "detected": detected,
        "note": note,
        "src_text": src_text,
        "cursor_prompt": prompt,
        "prompt_path": prompt_file,
    }
