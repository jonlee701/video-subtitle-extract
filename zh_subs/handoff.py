from __future__ import annotations

from pathlib import Path


def zh_srt_from_src(src_srt_path: Path) -> Path:
    name = src_srt_path.name
    if name.endswith(".src.srt"):
        return src_srt_path.with_name(name[: -len(".src.srt")] + ".zh.srt")
    return src_srt_path.with_name(src_srt_path.stem + ".zh.srt")


def prompt_path_from_src(src_srt_path: Path) -> Path:
    name = src_srt_path.name
    if name.endswith(".src.srt"):
        return src_srt_path.with_name(name[: -len(".src.srt")] + ".cursor-prompt.txt")
    return src_srt_path.with_name(src_srt_path.stem + ".cursor-prompt.txt")


def build_cursor_prompt(src_srt_path: Path, detected: str = "") -> str:
    src = Path(src_srt_path)
    zh = zh_srt_from_src(src)
    lang = f"识别语言：{detected}。" if detected else ""
    return (
        "请根据这份原文字幕，给出最贴近的简体中文翻译，并写成同目录的中文 SRT。\n"
        f"{lang}"
        "要求：\n"
        "1. 时间轴原样保留，不要覆盖 .src.srt。\n"
        "2. 先理解整段情境和说话人，再译；不要逐句词典对译。\n"
        "3. 听写明显错的词，按前后文还原。\n"
        "4. 中文按口语习惯来，不要截断意思。\n"
        f"5. 输出文件：{zh}\n\n"
        f"原文 SRT：{src}\n"
    )


def write_cursor_prompt(src_srt_path: Path, detected: str = "") -> tuple[Path, str]:
    text = build_cursor_prompt(src_srt_path, detected)
    path = prompt_path_from_src(Path(src_srt_path))
    path.write_text(text, encoding="utf-8")
    return path, text
