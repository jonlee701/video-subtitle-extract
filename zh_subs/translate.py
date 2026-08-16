from __future__ import annotations

import threading
import time

import requests
from opencc import OpenCC

from .srt import Cue

_CHINESE_CODES = {"zh", "zh-cn", "zh-tw", "yue", "chinese"}
_cc = OpenCC("t2s")
SENTENCE_TIMEOUT_SEC = 8
PROBE_TIMEOUT_SEC = 3
STOP_AFTER_FAILURES = 2


def is_chinese(language: str | None) -> bool:
    if not language:
        return False
    return language.lower() in _CHINESE_CODES


def to_simplified(text: str) -> str:
    return _cc.convert(text)


def google_reachable() -> bool:
    try:
        requests.get("https://translate.google.com", timeout=PROBE_TIMEOUT_SEC)
        return True
    except requests.RequestException:
        return False


def translate_cues(cues: list[Cue], source_lang: str | None, progress=None) -> tuple[list[Cue], str]:
    def emit(value: float, desc: str, **extra) -> None:
        if progress:
            progress(value, desc=desc, **extra)

    if is_chinese(source_lang):
        emit(
            1.0,
            "源语言是中文，只做本地繁转简，不联网。",
            step=2,
            backend="本地繁转简",
            translate_current=len(cues),
            translate_total=len(cues),
            eta_seconds=0,
        )
        return [Cue(c.start, c.end, to_simplified(c.text)) for c in cues], "源语言是中文，已本地转为简体，没有出网。"

    emit(
        0.0,
        f"第二步开始：先探测 Google（{PROBE_TIMEOUT_SEC} 秒不通就改备用）。每句最多 {SENTENCE_TIMEOUT_SEC} 秒，连续失败 {STOP_AFTER_FAILURES} 次则停。",
        step=2,
        backend="探测 Google",
        translate_current=0,
        translate_total=len(cues),
        sentence_timeout_sec=PROBE_TIMEOUT_SEC,
        sentence_started_at=time.time(),
        eta_seconds=None,
    )
    use_google = google_reachable()
    backend = "Google" if use_google else "备用"
    translated: list[Cue] = []
    used_backup = False
    used_original = False
    stopped_early = False
    consecutive_fail = 0
    durations: list[float] = []
    pending = [c for c in cues if c.text.strip()]
    total = max(len(pending), 1)

    for i, cue in enumerate(pending):
        text = cue.text.strip()
        avg = sum(durations[-5:]) / len(durations[-5:]) if durations else 2.0
        eta = avg * (total - i)
        emit(
            i / total,
            f"第二步：{i + 1}/{total} · 通道 {backend} · 本句最多 {SENTENCE_TIMEOUT_SEC} 秒 · 按当前速度大约还要 {_format_eta(eta)}",
            step=2,
            backend=backend,
            translate_current=i + 1,
            translate_total=total,
            sentence_timeout_sec=SENTENCE_TIMEOUT_SEC,
            sentence_started_at=time.time(),
            eta_seconds=eta,
        )

        started = time.time()
        zh = None
        if use_google:
            zh = _translate_google(text)
            if zh is None:
                use_google = False
                backend = "备用"
        if zh is None:
            zh = _translate_mymemory(text, source_lang)
            if zh is not None:
                used_backup = True
                backend = "备用"

        if zh is None:
            consecutive_fail += 1
            used_original = True
            translated.append(Cue(cue.start, cue.end, text))
            if consecutive_fail >= STOP_AFTER_FAILURES:
                stopped_early = True
                for rest in pending[i + 1 :]:
                    translated.append(Cue(rest.start, rest.end, rest.text.strip()))
                break
            continue

        consecutive_fail = 0
        durations.append(max(time.time() - started, 0.05))
        translated.append(Cue(cue.start, cue.end, to_simplified(zh)))

    if stopped_early:
        note = (
            f"连续 {STOP_AFTER_FAILURES} 句翻译失败，已中止第二步。"
            "请下载第一步的音频和原文 SRT，自行去 Google 翻译。"
        )
    elif used_original and not used_backup and not use_google:
        note = "翻译服务连不上，中文稿未生成。请用第一步的音频和原文 SRT 自行翻译。"
    elif used_original:
        note = "部分句子翻译失败，失败的句子保留了原文。"
    elif used_backup:
        note = "Google 翻译连不上，已用备用接口译成中文。"
    else:
        note = "第二步已用 Google 译成中文。"
    return translated, note


def _format_eta(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, rem = divmod(seconds, 60)
    if rem == 0:
        return f"{minutes} 分钟"
    return f"{minutes} 分 {rem} 秒"


def _translate_google(text: str) -> str | None:
    box: dict[str, str | None] = {"value": None}

    def run() -> None:
        try:
            from deep_translator import GoogleTranslator

            box["value"] = GoogleTranslator(source="auto", target="zh-CN").translate(text)
        except Exception:
            box["value"] = None

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(SENTENCE_TIMEOUT_SEC)
    if worker.is_alive():
        return None
    return box["value"]


def _translate_mymemory(text: str, source_lang: str | None) -> str | None:
    source = (source_lang or "autodetect").split("-")[0]
    try:
        response = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text[:450], "langpair": f"{source}|zh-CN"},
            timeout=SENTENCE_TIMEOUT_SEC,
        )
        response.raise_for_status()
        payload = response.json().get("responseData") or {}
        result = (payload.get("translatedText") or "").strip()
        if not result or result.lower() == text.lower():
            return None
        if "query length limit" in result.lower() or "invalid" in result.lower():
            return None
        return result
    except requests.RequestException:
        return None
