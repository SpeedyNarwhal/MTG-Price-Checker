from typing import Any

import pytest
import requests

from mtg_price_checker.app import update_check
from mtg_price_checker.app.update_check import _parse_version, check_for_update

EXE_URL = "https://github.com/SpeedyNarwhal/MTG-Price-Checker/releases/download/v0.3.0/MTG-Price-Checker.exe"
RELEASE_URL = "https://github.com/SpeedyNarwhal/MTG-Price-Checker/releases/tag/v0.3.0"


class _FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def json(self) -> Any:
        return self._payload


def _release(tag: str = "v0.3.0", *, with_exe: bool = True) -> dict[str, Any]:
    assets = [{"name": "notes.txt", "browser_download_url": "https://example.com/notes.txt"}]
    if with_exe:
        assets.append({"name": "MTG-Price-Checker.exe", "browser_download_url": EXE_URL})
    return {
        "tag_name": tag,
        "name": f"{tag} — Something new",
        "html_url": RELEASE_URL,
        "assets": assets,
    }


def _serve(monkeypatch, response: Any) -> list[str]:
    calls: list[str] = []

    def fake_get(url: str, **_kwargs: Any) -> Any:
        calls.append(url)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(update_check.requests, "get", fake_get)
    return calls


def test_newer_release_points_at_exe_asset(monkeypatch) -> None:
    _serve(monkeypatch, _FakeResponse(_release("v0.3.0")))

    info = check_for_update("0.2.2")

    assert info["update_available"] is True
    assert info["latest_version"] == "0.3.0"
    assert info["current_version"] == "0.2.2"
    assert info["download_url"] == EXE_URL
    assert info["release_url"] == RELEASE_URL
    assert info["release_name"] == "v0.3.0 — Something new"


def test_same_version_is_not_an_update(monkeypatch) -> None:
    _serve(monkeypatch, _FakeResponse(_release("v0.2.2")))

    assert check_for_update("0.2.2")["update_available"] is False


def test_older_remote_version_is_not_an_update(monkeypatch) -> None:
    _serve(monkeypatch, _FakeResponse(_release("v0.2.1")))

    assert check_for_update("0.2.2")["update_available"] is False


@pytest.mark.parametrize(
    "response",
    [
        requests.ConnectionError("offline"),
        _FakeResponse({"message": "API rate limit exceeded"}, status_code=403),
        _FakeResponse(["not", "a", "dict"]),
        _FakeResponse(_release("nightly-build")),
    ],
)
def test_failures_report_no_update(monkeypatch, response: Any) -> None:
    _serve(monkeypatch, response)

    info = check_for_update("0.2.2")

    assert info["update_available"] is False
    assert info["current_version"] == "0.2.2"


def test_missing_exe_asset_falls_back_to_release_page(monkeypatch) -> None:
    _serve(monkeypatch, _FakeResponse(_release("v0.3.0", with_exe=False)))

    assert check_for_update("0.2.2")["download_url"] == RELEASE_URL


def test_parse_version_compares_numerically() -> None:
    assert _parse_version("v0.2.10") > _parse_version("0.2.9")
    assert _parse_version("v1.0") == _parse_version("1.0.0")
    assert _parse_version("garbage") is None


def test_get_update_info_queries_github_once(monkeypatch) -> None:
    calls = _serve(monkeypatch, _FakeResponse(_release("v0.3.0")))
    monkeypatch.setattr(update_check, "_cached", None)

    first = update_check.get_update_info()
    second = update_check.get_update_info()

    assert first is second
    assert len(calls) == 1
