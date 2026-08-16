from __future__ import annotations

import re
from pathlib import Path

DOWNLOAD_DIR = Path.home() / "Downloads" / "zh-subtitles"
UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\n\r]+')


def sanitize_name(title: str) -> str:
    name = UNSAFE_NAME.sub("_", (title or "").strip())
    name = re.sub(r"_+", "_", name).strip(" ._")
    return (name[:80] or "video")
