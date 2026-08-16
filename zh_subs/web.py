from __future__ import annotations

import os
import subprocess
import sys
import time

HOST = "127.0.0.1"
SUBS_PORT = 8765
FETCH_PORT = 8766


def _spawn(module: str) -> subprocess.Popen:
    env = os.environ.copy()
    env["ZH_SUBS_NO_OPEN"] = "1"
    return subprocess.Popen([sys.executable, "-m", module], env=env, cwd=str(_repo_root()))


def _repo_root():
    from pathlib import Path

    return Path(__file__).resolve().parent.parent


def run_web() -> None:
    subs = _spawn("zh_subs.web_subs")
    fetch = _spawn("zh_subs.web_fetch")
    time.sleep(0.5)
    print(f"字幕听写：http://{HOST}:{SUBS_PORT}/", flush=True)
    print(f"抓取 m3u8：http://{HOST}:{FETCH_PORT}/", flush=True)
    if os.environ.get("ZH_SUBS_NO_OPEN") != "1":
        subprocess.run(
            ["open", f"http://{HOST}:{SUBS_PORT}/", f"http://{HOST}:{FETCH_PORT}/"],
            check=False,
        )
    procs = {"subs": subs, "fetch": fetch}
    modules = {"subs": "zh_subs.web_subs", "fetch": "zh_subs.web_fetch"}
    try:
        while True:
            time.sleep(0.8)
            for name, module in modules.items():
                proc = procs[name]
                if proc.poll() is not None:
                    print(f"{name} 已退出，正在重启…", flush=True)
                    procs[name] = _spawn(module)
    except KeyboardInterrupt:
        print("\n已关闭。", flush=True)
    finally:
        for proc in procs.values():
            if proc.poll() is None:
                proc.terminate()
        for proc in procs.values():
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
