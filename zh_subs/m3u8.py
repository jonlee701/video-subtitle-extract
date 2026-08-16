from __future__ import annotations

import html as html_lib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .media import ffmpeg_exe
from .paths import DOWNLOAD_DIR, sanitize_name as _sanitize_name

BROWSERS_DIR = Path(__file__).resolve().parent.parent / ".playwright-browsers"
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(BROWSERS_DIR)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DRM_MARKERS = ("SAMPLE-AES", "SAMPLE-AES-CTR", "com.apple.streamingkeydelivery", "skd://")
M3U8_IN_URL = re.compile(r"\.m3u8($|[?#])", re.I)
ABS_M3U8 = re.compile(r"https?://[^\s\"'<>]+?\.m3u8[^\s\"'<>]*", re.I)
QUOTED_M3U8 = re.compile(r"""['"]([^'"]+?\.m3u8[^'"]*)['"]""", re.I)
SAFE_MEDIA_EXT = (".ts", ".m4s", ".mp4", ".aac", ".cmfv", ".cmfa")


def is_http_url(value: str) -> bool:
    parsed = urlparse((value or "").strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def looks_like_m3u8(url: str) -> bool:
    return bool(M3U8_IN_URL.search(urlparse(url).path or url))


def default_headers(page_url: str = "") -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if page_url:
        headers["Referer"] = page_url
        parsed = urlparse(page_url)
        if parsed.scheme and parsed.netloc:
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
    return headers


def _cookie_header(cookies: list[dict]) -> str:
    return "; ".join(f"{item['name']}={item['value']}" for item in cookies if item.get("name"))


def _output_path(title: str) -> Path:
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return DOWNLOAD_DIR / f"{_sanitize_name(title)}-{stamp}.mp4"


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 30) -> bytes:
    merged = default_headers()
    if headers:
        merged.update({k: v for k, v in headers.items() if v})
    req = Request(url, headers=merged)
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def http_get_text(url: str, headers: dict[str, str] | None = None, timeout: int = 30) -> str:
    data = http_get(url, headers=headers, timeout=timeout)
    return data.decode("utf-8", errors="replace")


def _normalize_found_url(raw: str, page_url: str) -> str:
    text = html_lib.unescape(raw.strip().rstrip("\\").rstrip(".,);"))
    text = text.replace("\\/", "/").replace("\\u0026", "&")
    if text.startswith("//"):
        text = "https:" + text
    if not text.startswith("http"):
        text = urljoin(page_url, text)
    return text.split("#")[0]


def extract_m3u8_from_html(html: str, page_url: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    blob = html.replace("\\/", "/").replace("\\u0026", "&")

    def add(raw: str) -> None:
        try:
            url = _normalize_found_url(raw, page_url)
        except Exception:
            return
        if not is_http_url(url) or not looks_like_m3u8(url):
            return
        if url in seen:
            return
        seen.add(url)
        found.append(url)

    for match in ABS_M3U8.finditer(blob):
        add(match.group(0))
    for match in QUOTED_M3U8.finditer(blob):
        add(match.group(1))
    return found


def _is_drm(text: str) -> bool:
    upper = text.upper()
    if "METHOD=AES-128" in upper and "SAMPLE-AES" not in upper:
        return False
    return any(marker.upper() in upper for marker in DRM_MARKERS)


def _is_vod(text: str) -> bool:
    return "#EXT-X-ENDLIST" in text or "PLAYLIST-TYPE:VOD" in text.upper()


def _extinf_duration(text: str) -> float | None:
    total = 0.0
    found = False
    for match in re.finditer(r"#EXTINF:([0-9.]+)", text):
        total += float(match.group(1))
        found = True
    return total if found else None


def _parse_master_variants(text: str, playlist_url: str) -> list[dict]:
    variants: list[dict] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        meta = line.split(":", 1)[1]
        parsed: dict[str, str] = {}
        for key, quoted, plain in re.findall(r'([A-Z0-9-]+)=(?:"([^"]+)"|([^,]+))', meta, re.I):
            parsed[key.upper()] = quoted or plain
        if index + 1 >= len(lines):
            continue
        media = lines[index + 1]
        if media.startswith("#"):
            continue
        url = urljoin(playlist_url, media)
        resolution = parsed.get("RESOLUTION") or ""
        bandwidth = parsed.get("BANDWIDTH") or ""
        rate = f"{int(bandwidth) // 1000}kbps" if bandwidth.isdigit() else ""
        label_bits = [part for part in (resolution, rate) if part]
        variants.append(
            {
                "url": url,
                "label": " / ".join(label_bits) or "子流",
                "resolution": resolution,
                "bandwidth": int(bandwidth) if bandwidth.isdigit() else 0,
                "is_master": False,
            }
        )
    variants.sort(key=lambda item: (item["bandwidth"], item["resolution"]), reverse=True)
    return variants


def inspect_playlist(url: str, headers: dict[str, str] | None = None) -> dict:
    text = http_get_text(url, headers=headers)
    drm = _is_drm(text)
    variants = _parse_master_variants(text, url)
    is_master = bool(variants) or "#EXT-X-STREAM-INF:" in text
    duration = None if is_master else _extinf_duration(text)
    live = (not is_master) and (not _is_vod(text))
    if is_master and variants:
        try:
            media = http_get_text(variants[0]["url"], headers=headers)
            drm = drm or _is_drm(media)
            live = not _is_vod(media)
            duration = _extinf_duration(media)
        except Exception:
            pass
    return {
        "url": url,
        "is_master": is_master,
        "live": live,
        "drm": drm,
        "duration": duration,
        "variants": variants,
        "label": ("主列表（自动最高画质）" if is_master else "媒体列表")
        + (" · 直播" if live else "")
        + (" · DRM" if drm else ""),
    }


def _public_candidate(item: dict) -> dict:
    return {
        "url": item["url"],
        "label": item.get("label") or item["url"],
        "resolution": item.get("resolution") or "",
        "bandwidth": item.get("bandwidth") or 0,
        "is_master": bool(item.get("is_master")),
        "live": bool(item.get("live")),
        "drm": bool(item.get("drm")),
        "duration": item.get("duration"),
    }


def _merge_headers(base: dict[str, str], extra: dict[str, str] | None) -> dict[str, str]:
    merged = dict(base)
    if extra:
        for key, value in extra.items():
            if value:
                merged[key] = value
    return merged


def _ensure_playwright_browser(progress=None) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        exe = Path(playwright.chromium.executable_path)
        if exe.exists():
            return
    if progress:
        progress("首次使用需下载 Chromium，请稍等…")
    result = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"安装浏览器失败。\n{detail[-500:]}")


def discover_from_browser(
    page_url: str,
    timeout_sec: float = 28.0,
    cancel: threading.Event | None = None,
    progress=None,
) -> tuple[str, list[dict]]:
    from playwright.sync_api import sync_playwright

    _ensure_playwright_browser(progress=progress)
    if progress:
        progress("正在打开网页，请在弹出的窗口里点一下播放…")

    found: list[dict] = []
    seen: set[str] = set()
    title = ""

    def consider(url: str, req_headers: dict[str, str], cookies: list[dict], force: bool = False) -> None:
        if not force and not looks_like_m3u8(url):
            return
        clean = url.split("#")[0]
        if clean in seen:
            return
        seen.add(clean)
        headers = default_headers(page_url)
        headers.update({k.title(): v for k, v in (req_headers or {}).items() if v})
        cookie = _cookie_header(cookies)
        if cookie:
            headers["Cookie"] = cookie
        found.append({"url": clean, "headers": headers})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=USER_AGENT,
            locale="zh-CN",
            viewport={"width": 1280, "height": 800},
            ignore_https_errors=True,
        )

        def on_request(request) -> None:
            try:
                consider(request.url, request.headers, context.cookies())
            except Exception:
                return

        def on_response(response) -> None:
            try:
                ctype = (response.headers or {}).get("content-type", "").lower()
                force = "mpegurl" in ctype
                consider(response.url, response.request.headers, context.cookies(), force=force)
            except Exception:
                return

        context.on("request", on_request)
        context.on("response", on_response)
        page = context.new_page()
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=int(timeout_sec * 1000))
            title = page.title() or ""
            try:
                html = page.content()
                for url in extract_m3u8_from_html(html, page_url):
                    consider(url, {}, context.cookies())
            except Exception:
                pass
            try:
                page.evaluate(
                    """() => {
                      const video = document.querySelector('video');
                      if (video) {
                        video.muted = true;
                        video.play().catch(() => {});
                      }
                      const nodes = [...document.querySelectorAll('button, div, span, a, i')];
                      const play = nodes.find((el) => /播放|play/i.test(
                        `${el.innerText || ''} ${el.className || ''} ${el.id || ''}`
                      ));
                      if (play) play.click();
                    }"""
                )
            except Exception:
                pass

            deadline = time.time() + timeout_sec
            last_count = 0
            stable_since = time.time()
            while time.time() < deadline:
                if cancel and cancel.is_set():
                    break
                if progress:
                    progress(f"正在监听视频请求…已找到 {len(found)} 条 m3u8")
                if len(found) != last_count:
                    last_count = len(found)
                    stable_since = time.time()
                elif last_count > 0 and time.time() - stable_since >= 2.5:
                    break
                page.wait_for_timeout(300)
            title = page.title() or title
        finally:
            context.close()
            browser.close()

    return title, found


def discover_from_html(page_url: str) -> list[dict]:
    html = http_get_text(page_url, headers=default_headers(page_url))
    headers = default_headers(page_url)
    return [{"url": url, "headers": headers} for url in extract_m3u8_from_html(html, page_url)]


def expand_candidates(raw_items: list[dict], page_url: str) -> list[dict]:
    expanded: list[dict] = []
    seen: set[str] = set()
    for item in raw_items:
        url = item["url"]
        headers = _merge_headers(default_headers(page_url), item.get("headers"))
        try:
            info = inspect_playlist(url, headers=headers)
        except Exception:
            info = {
                "url": url,
                "is_master": looks_like_m3u8(url),
                "live": False,
                "drm": False,
                "duration": None,
                "variants": [],
                "label": "m3u8",
            }
        record = {
            **info,
            "headers": headers,
            "page_url": page_url,
        }
        if record["url"] not in seen:
            seen.add(record["url"])
            expanded.append(record)
        for variant in info.get("variants") or []:
            if variant["url"] in seen:
                continue
            seen.add(variant["url"])
            expanded.append(
                {
                    "url": variant["url"],
                    "label": variant["label"],
                    "resolution": variant.get("resolution") or "",
                    "bandwidth": variant.get("bandwidth") or 0,
                    "is_master": False,
                    "live": bool(info.get("live")),
                    "drm": bool(info.get("drm")),
                    "duration": info.get("duration"),
                    "headers": headers,
                    "page_url": page_url,
                }
            )
    expanded.sort(key=lambda item: (item.get("is_master", False), item.get("bandwidth") or 0), reverse=True)
    return expanded


def discover_streams(
    page_url: str,
    cancel: threading.Event | None = None,
    progress=None,
) -> dict:
    url = (page_url or "").strip()
    if not is_http_url(url):
        raise ValueError("请输入 http 或 https 链接。")

    if looks_like_m3u8(url):
        if progress:
            progress("这是直接的 m3u8 地址，正在解析…")
        candidates = expand_candidates([{"url": url, "headers": default_headers(url)}], url)
        return {"title": "m3u8", "page_url": url, "candidates": candidates}

    raw: list[dict] = []
    title = ""
    try:
        if progress:
            progress("先扫一遍网页源码…")
        raw.extend(discover_from_html(url))
    except Exception:
        pass

    if cancel and cancel.is_set():
        raise RuntimeError("已取消。")

    try:
        title, browser_items = discover_from_browser(url, cancel=cancel, progress=progress)
        raw.extend(browser_items)
    except ImportError as exc:
        if not raw:
            raise RuntimeError("缺少 playwright。请先安装：pip install playwright && playwright install chromium") from exc
    except Exception as exc:
        if not raw:
            raise RuntimeError(f"打开网页失败：{exc}") from exc

    # de-dupe raw urls, keep richer headers
    merged: dict[str, dict] = {}
    for item in raw:
        merged[item["url"]] = item
    candidates = expand_candidates(list(merged.values()), url)
    if not candidates:
        raise RuntimeError("没找到 m3u8。可把开发者工具 Network 里的 .m3u8 地址直接贴进来。")
    return {"title": title or urlparse(url).netloc, "page_url": url, "candidates": candidates}


def _segment_urls(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def _needs_local_fetch(text: str) -> bool:
    if re.search(r"METHOD=AES-128", text, re.I):
        return True
    for line in _segment_urls(text):
        path = urlparse(line).path.lower()
        if not any(path.endswith(ext) for ext in SAFE_MEDIA_EXT):
            return True
    return False


def _proxy_prefix(text: str) -> str | None:
    for line in _segment_urls(text):
        if "workers.dev/" in line:
            parsed = urlparse(line)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}/"
    return None


def _maybe_proxy_url(url: str, prefix: str | None) -> str:
    if not prefix:
        return url
    parsed = urlparse(url)
    if "workers.dev" in (parsed.netloc or ""):
        return url
    rest = parsed.netloc + parsed.path
    if parsed.query:
        rest += "?" + parsed.query
    return prefix + rest


def http_get_to_file(url: str, dest: Path, headers: dict[str, str] | None = None, timeout: int = 60) -> None:
    merged = default_headers()
    if headers:
        merged.update({k: v for k, v in headers.items() if v})
    last: Exception | None = None
    for attempt in range(3):
        try:
            req = Request(url, headers=merged)
            with urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            if dest.exists() and dest.stat().st_size > 0:
                return
            last = RuntimeError("空文件")
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"分片下载失败：{url}\n{last}")


def _rewrite_key_line(
    line: str,
    playlist_url: str,
    headers: dict[str, str],
    workdir: Path,
    prefix: str | None,
) -> str:
    match = re.search(r'URI="([^"]+)"', line) or re.search(r"URI=([^,]+)", line)
    if not match:
        return line
    key_url = urljoin(playlist_url, match.group(1).strip().strip('"'))
    key_url = _maybe_proxy_url(key_url, prefix)
    key_path = workdir / "key.bin"
    if not key_path.exists() or key_path.stat().st_size == 0:
        key_path.write_bytes(http_get(key_url, headers=headers))
    return re.sub(r'URI="[^"]+"', 'URI="key.bin"', line, count=1)


def materialize_local_playlist(
    text: str,
    playlist_url: str,
    headers: dict[str, str],
    workdir: Path,
    cancel: threading.Event | None = None,
    progress=None,
) -> Path:
    workdir.mkdir(parents=True, exist_ok=True)
    prefix = _proxy_prefix(text)
    urls = _segment_urls(text)
    total = max(len(urls), 1)
    out_lines: list[str] = []
    index = 0
    for line in text.splitlines():
        if cancel and cancel.is_set():
            raise RuntimeError("已取消。")
        raw = line.strip()
        if raw.startswith("#EXT-X-KEY:"):
            out_lines.append(_rewrite_key_line(raw, playlist_url, headers, workdir, prefix))
            continue
        if not raw or raw.startswith("#"):
            out_lines.append(raw)
            continue
        seg_url = _maybe_proxy_url(urljoin(playlist_url, raw), prefix)
        dest = workdir / f"{index:05d}.ts"
        http_get_to_file(seg_url, dest, headers=headers)
        out_lines.append(dest.name)
        index += 1
        if progress:
            progress(min(index / total, 0.95), f"正在下载分片 {index}/{total}")
    playlist = workdir / "index.m3u8"
    playlist.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return playlist


def _ffmpeg_headers_arg(headers: dict[str, str]) -> str:
    skip = {"user-agent", "referer"}
    lines = [f"{key}: {value}" for key, value in headers.items() if key.lower() not in skip and value]
    return "".join(f"{line}\r\n" for line in lines)


def _parse_ffmpeg_time(line: str) -> float | None:
    match = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _run_ffmpeg_mux(
    input_url: str,
    dest: Path,
    hdrs: dict[str, str],
    duration: float | None,
    cancel: threading.Event | None,
    progress,
    proc_holder: dict | None,
    local: bool = False,
) -> Path:
    header_arg = "" if local else _ffmpeg_headers_arg(hdrs)
    attempts = [
        ["-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"],
        ["-c", "copy", "-movflags", "+faststart"],
        ["-c:v", "copy", "-c:a", "aac", "-movflags", "+faststart"],
    ]
    last_error = ""
    for extra in attempts:
        if cancel and cancel.is_set():
            raise RuntimeError("已取消。")
        cmd = [
            ffmpeg_exe(),
            "-y",
            "-loglevel",
            "info",
            "-stats",
            "-protocol_whitelist",
            "file,crypto,data" if local else "file,http,https,tcp,tls,crypto",
            "-allowed_extensions",
            "ALL",
        ]
        if not local:
            cmd.extend(
                [
                    "-reconnect",
                    "1",
                    "-reconnect_streamed",
                    "1",
                    "-reconnect_delay_max",
                    "5",
                    "-user_agent",
                    hdrs.get("User-Agent", USER_AGENT),
                ]
            )
            if hdrs.get("Referer"):
                cmd.extend(["-referer", hdrs["Referer"]])
            if header_arg:
                cmd.extend(["-headers", header_arg])
        cmd.extend(["-i", input_url, *extra, str(dest)])
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        if proc_holder is not None:
            proc_holder["proc"] = proc
        err_lines: list[str] = []
        assert proc.stderr is not None
        for line in proc.stderr:
            err_lines.append(line)
            if cancel and cancel.is_set():
                proc.kill()
                raise RuntimeError("已取消。")
            elapsed = _parse_ffmpeg_time(line)
            if elapsed is not None and progress:
                if duration and duration > 0:
                    progress(min(elapsed / duration, 0.99), f"正在封装… {elapsed:.0f}s / {duration:.0f}s")
                else:
                    progress(None, f"正在封装… 已写入 {elapsed:.0f}s")
        code = proc.wait()
        if proc_holder is not None:
            proc_holder["proc"] = None
        if code == 0 and dest.exists() and dest.stat().st_size > 0:
            if progress:
                progress(1.0, "下载完成。")
            return dest
        last_error = "".join(err_lines[-30:]).strip()
        if dest.exists():
            dest.unlink(missing_ok=True)
    raise RuntimeError(f"下载失败。\n{last_error[-800:]}")


def download_hls(
    url: str,
    headers: dict[str, str] | None = None,
    title: str = "video",
    output_path: str | Path | None = None,
    duration: float | None = None,
    cancel: threading.Event | None = None,
    progress=None,
    proc_holder: dict | None = None,
) -> Path:
    dest = Path(output_path) if output_path else _output_path(title)
    dest.parent.mkdir(parents=True, exist_ok=True)
    hdrs = _merge_headers(default_headers(url), headers)
    text = http_get_text(url, headers=hdrs)
    playlist_url = url
    if "#EXT-X-STREAM-INF:" in text:
        variants = _parse_master_variants(text, url)
        if variants:
            playlist_url = variants[0]["url"]
            text = http_get_text(playlist_url, headers=hdrs)
    if duration is None:
        duration = _extinf_duration(text)

    def local_then_mux() -> Path:
        workdir = dest.with_name(dest.stem + ".hls")
        try:
            index = materialize_local_playlist(
                text,
                playlist_url,
                hdrs,
                workdir,
                cancel=cancel,
                progress=progress,
            )
            return _run_ffmpeg_mux(
                str(index),
                dest,
                hdrs,
                duration,
                cancel,
                progress,
                proc_holder,
                local=True,
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    if _needs_local_fetch(text):
        return local_then_mux()
    try:
        return _run_ffmpeg_mux(playlist_url, dest, hdrs, duration, cancel, progress, proc_holder, local=False)
    except RuntimeError:
        return local_then_mux()


def public_candidates(candidates: list[dict]) -> list[dict]:
    return [_public_candidate(item) for item in candidates]
