from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

_DEFAULT_CDP_URL = "http://127.0.0.1:9222"
_DEFAULT_CDP_PORT = 9222
DEFAULT_PROFILE_DIR = Path.home() / ".mtg-chrome-profile"
DECK_BUILDER_URL = "https://imaginaire.com/fr/magic/constructeur-de-deck.html"

_OFFSCREEN_POSITION = -32000
_WINDOW_WIDTH = 1280
_WINDOW_HEIGHT = 900
_VISIBLE_POSITION = 100

# Off-screen windows count as occluded; without these flags Chrome throttles the
# page timers that Cloudflare's challenge script depends on.
_HIDDEN_WINDOW_ARGS = (
    f"--window-position={_OFFSCREEN_POSITION},{_OFFSCREEN_POSITION}",
    f"--window-size={_WINDOW_WIDTH},{_WINDOW_HEIGHT}",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
)
_COMMON_ARGS = (
    "--no-first-run",
    "--no-default-browser-check",
)

_WINDOWS_CHROME_CANDIDATES = (
    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    / "Google"
    / "Chrome"
    / "Application"
    / "chrome.exe",
    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    / "Google"
    / "Chrome"
    / "Application"
    / "chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
)
_POSIX_CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

_lock = threading.Lock()
_managed_process: subprocess.Popen[bytes] | None = None
_managed_cdp_url: str | None = None


@dataclass(frozen=True)
class ChromeSession:
    cdp_url: str
    launched_by_app: bool
    chrome_path: str | None = None
    user_data_dir: str | None = None


def default_cdp_url() -> str:
    return _DEFAULT_CDP_URL


def find_chrome_executable() -> Path | None:
    for candidate in _WINDOWS_CHROME_CANDIDATES:
        if candidate.is_file():
            return candidate
    if _MAC_CHROME.is_file():
        return _MAC_CHROME
    for name in _POSIX_CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def cdp_status(cdp_url: str = _DEFAULT_CDP_URL) -> dict[str, object]:
    version_url = cdp_url.rstrip("/") + "/json/version"
    try:
        response = requests.get(version_url, timeout=2)
        response.raise_for_status()
        payload = response.json()
        return {
            "reachable": True,
            "cdp_url": cdp_url,
            "browser": payload.get("Browser"),
            "web_socket_debugger_url": payload.get("webSocketDebuggerUrl"),
        }
    except Exception as exc:
        return {
            "reachable": False,
            "cdp_url": cdp_url,
            "error": str(exc),
        }


def wait_for_cdp(
    cdp_url: str = _DEFAULT_CDP_URL,
    *,
    timeout_seconds: float = 60.0,
    poll_seconds: float = 0.5,
) -> dict[str, object]:
    deadline = time.time() + timeout_seconds
    last_status: dict[str, object] = cdp_status(cdp_url)
    while time.time() < deadline:
        last_status = cdp_status(cdp_url)
        if last_status.get("reachable"):
            return last_status
        time.sleep(poll_seconds)
    raise TimeoutError(
        f"Chrome CDP did not become reachable at {cdp_url} within {timeout_seconds:.0f}s."
    )


def build_chrome_args(
    chrome: Path,
    *,
    cdp_port: int,
    user_data_dir: Path,
    start_url: str | None,
    hidden: bool,
) -> list[str]:
    args = [
        str(chrome),
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={user_data_dir}",
        *_COMMON_ARGS,
    ]
    if hidden:
        args.extend(_HIDDEN_WINDOW_ARGS)
    if start_url is not None:
        args.append(start_url)
    return args


def launch_chrome_for_imaginaire(
    *,
    cdp_port: int = _DEFAULT_CDP_PORT,
    profile_dir: Path | None = None,
    open_deck_builder: bool = True,
    hidden: bool = True,
) -> dict[str, object]:
    global _managed_process, _managed_cdp_url

    chrome = find_chrome_executable()
    if chrome is None:
        raise FileNotFoundError(
            "Could not find Google Chrome. Install Chrome or start it manually with "
            "--remote-debugging-port=9222."
        )

    user_data_dir = profile_dir or DEFAULT_PROFILE_DIR
    user_data_dir.mkdir(parents=True, exist_ok=True)
    cdp_url = f"http://127.0.0.1:{cdp_port}"

    args = build_chrome_args(
        chrome,
        cdp_port=cdp_port,
        user_data_dir=user_data_dir,
        start_url=DECK_BUILDER_URL if open_deck_builder else None,
        hidden=hidden,
    )

    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with _lock:
        _managed_process = process
        _managed_cdp_url = cdp_url

    return {
        "launched": True,
        "launched_by_app": True,
        "chrome_path": str(chrome),
        "user_data_dir": str(user_data_dir),
        "cdp_url": cdp_url,
        "deck_builder_url": DECK_BUILDER_URL if open_deck_builder else None,
        "hidden": hidden,
        "pid": process.pid,
    }


def ensure_chrome_for_imaginaire(
    *,
    cdp_url: str | None = None,
    profile_dir: Path | None = None,
    timeout_seconds: float = 60.0,
) -> ChromeSession:
    """Reuse a reachable CDP Chrome; otherwise launch a hidden one on the same port."""
    target_url = cdp_url or _DEFAULT_CDP_URL
    status = cdp_status(target_url)
    if status.get("reachable"):
        return ChromeSession(cdp_url=target_url, launched_by_app=False)

    launched = launch_chrome_for_imaginaire(
        cdp_port=_cdp_port(target_url),
        profile_dir=profile_dir,
        open_deck_builder=True,
        hidden=True,
    )
    try:
        wait_for_cdp(target_url, timeout_seconds=timeout_seconds)
    except Exception:
        close_managed_chrome()
        raise
    return ChromeSession(
        cdp_url=target_url,
        launched_by_app=True,
        chrome_path=str(launched.get("chrome_path")),
        user_data_dir=str(launched.get("user_data_dir")),
    )


def close_managed_chrome() -> dict[str, object]:
    """Close Chrome only if this app launched it."""
    global _managed_process, _managed_cdp_url

    with _lock:
        process = _managed_process
        cdp_url = _managed_cdp_url
        _managed_process = None
        _managed_cdp_url = None

    if process is None:
        return {"closed": False, "reason": "no_managed_chrome"}

    if process.poll() is not None:
        return {"closed": False, "reason": "already_exited", "cdp_url": cdp_url}

    _kill_process_tree(process)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass

    return {"closed": True, "cdp_url": cdp_url, "pid": process.pid}


def show_window(page: Any) -> None:
    _set_window_bounds(page, left=_VISIBLE_POSITION, top=_VISIBLE_POSITION)
    try:
        page.bring_to_front()
    except Exception:
        pass


def hide_window(page: Any) -> None:
    _set_window_bounds(page, left=_OFFSCREEN_POSITION, top=_OFFSCREEN_POSITION)


def _set_window_bounds(page: Any, *, left: int, top: int) -> None:
    session = page.context.new_cdp_session(page)
    try:
        window = session.send("Browser.getWindowForTarget")
        window_id = window["windowId"]
        # Bounds can't be changed while minimized/maximized; normalize first.
        session.send(
            "Browser.setWindowBounds",
            {"windowId": window_id, "bounds": {"windowState": "normal"}},
        )
        session.send(
            "Browser.setWindowBounds",
            {
                "windowId": window_id,
                "bounds": {
                    "left": left,
                    "top": top,
                    "width": _WINDOW_WIDTH,
                    "height": _WINDOW_HEIGHT,
                },
            },
        )
    finally:
        try:
            session.detach()
        except Exception:
            pass


def _cdp_port(cdp_url: str) -> int:
    return urlparse(cdp_url).port or _DEFAULT_CDP_PORT


def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
