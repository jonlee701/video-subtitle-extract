#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys

# huggingface.co 在国内经常连不上；未手动指定时走镜像。
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


def run_cli(args: argparse.Namespace) -> int:
    from zh_subs.asr import LANGUAGE_CHOICES
    from zh_subs.pipeline import generate_chinese_srt

    language = LANGUAGE_CHOICES.get(args.language, args.language)
    if language == "auto" or args.language == "自动检测":
        language = None

    def progress(value: float, desc: str = "", **_extra) -> None:
        percent = int(value * 100)
        print(f"[{percent:3d}%] {desc}", flush=True)

    result = generate_chinese_srt(
        args.video,
        output_path=args.output,
        language=language,
        model_size=args.model,
        progress=progress,
    )
    print(f"识别语言：{result['detected']}")
    print(f"音频：{result['audio_path']}")
    print(f"原文字幕：{result['src_srt_path']}")
    print(f"发给 Cursor 的提示：{result['prompt_path']}")
    if result["note"]:
        print(result["note"])
    print(result["cursor_prompt"])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="为视频生成简体中文 SRT 字幕")
    parser.add_argument("video", nargs="?", help="视频文件路径。不填则打开窗口界面")
    parser.add_argument("-o", "--output", help="输出的 .srt 路径")
    parser.add_argument(
        "-l",
        "--language",
        default="自动检测",
        help="源语言，例如 en / ja / ko，或「自动检测」",
    )
    parser.add_argument("-m", "--model", default="small", choices=["tiny", "base", "small", "medium"])
    parser.add_argument("--subs-only", action="store_true", help="只启动字幕听写（8765）")
    parser.add_argument("--fetch-only", action="store_true", help="只启动 m3u8 抓取（8766）")
    args = parser.parse_args()

    if args.fetch_only:
        from zh_subs.web_fetch import run_fetch

        run_fetch()
        return 0
    if args.subs_only:
        from zh_subs.web_subs import run_subs

        run_subs()
        return 0
    if not args.video:
        from zh_subs.web import run_web

        run_web()
        return 0

    try:
        return run_cli(args)
    except Exception as exc:  # noqa: BLE001
        print(f"出错了：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
