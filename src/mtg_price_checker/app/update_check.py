from __future__ import annotations

import re
import threading
from typing import Any

import requests

from mtg_price_checker import __version__

LATEST_RELEASE_URL = "https://api.github.com/repos/SpeedyNarwhal/MTG-Price-Checker/releases/latest"
_TIMEOUT_SECONDS = 3
_VERSION_PATTERN = re.compile(r"^v?(\d+(?:\.\d+)*)$")

_lock = threading.Lock()
_cached: dict[str, Any] | None = None


def get_update_info() -> dict[str, Any]:
    """Update status for this app run; GitHub is queried at most once per process."""
    global _cached
    with _lock:
        if _cached is None:
            _cached = check_for_update(__version__)
        return _cached


def check_for_update(current: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "current_version": current,
        "latest_version": None,
        "update_available": False,
        "release_url": None,
        "download_url": None,
        "release_name": None,
    }

    try:
        response = requests.get(
            LATEST_RELEASE_URL,
            headers={"Accept": "application/vnd.github+json"},
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        release = response.json()
    except Exception:
        return info

    if not isinstance(release, dict):
        return info

    tag = release.get("tag_name")
    latest = _parse_version(tag) if isinstance(tag, str) else None
    installed = _parse_version(current)
    if latest is None or installed is None:
        return info

    release_url = release.get("html_url") if isinstance(release.get("html_url"), str) else None
    info.update(
        latest_version=tag.lstrip("v"),
        update_available=latest > installed,
        release_url=release_url,
        download_url=_exe_download_url(release) or release_url,
        release_name=release.get("name") if isinstance(release.get("name"), str) else None,
    )
    return info


def _exe_download_url(release: dict[str, Any]) -> str | None:
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if isinstance(name, str) and name.lower().endswith(".exe") and isinstance(url, str):
            return url
    return None


def _parse_version(value: str) -> tuple[int, ...] | None:
    match = _VERSION_PATTERN.match(value.strip())
    if match is None:
        return None
    parts = [int(part) for part in match.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)
