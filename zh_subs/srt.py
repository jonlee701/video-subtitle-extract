from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Cue:
    start: float
    end: float
    text: str


def format_timestamp(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    millis = int(round(seconds * 1000))
    hours, rem = divmod(millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def wrap_chinese(text: str, max_chars: int = 18) -> str:
    text = text.strip()
    if re.search(r"[\u4e00-\u9fff]", text):
        text = re.sub(r"\s+", "", text)
        if len(text) <= max_chars:
            return text
        mid = min(max_chars, max(1, len(text) // 2))
        return text[:mid] + "\n" + text[mid : mid + max_chars]
    if len(text) <= 42:
        return text
    cut = text.rfind(" ", 0, 42)
    if cut < 12:
        cut = 42
    return text[:cut].strip() + "\n" + text[cut:].strip()[:42]


def cues_to_text(cues: list[Cue]) -> str:
    return "\n".join(cue.text.strip() for cue in cues if cue.text.strip())


def write_srt(cues: list[Cue], output_path: Path) -> Path:
    lines: list[str] = []
    index = 1
    for cue in cues:
        text = cue.text.strip()
        if not text:
            continue
        if cue.end <= cue.start:
            continue
        lines.append(str(index))
        lines.append(f"{format_timestamp(cue.start)} --> {format_timestamp(cue.end)}")
        lines.append(wrap_chinese(text))
        lines.append("")
        index += 1
    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path
