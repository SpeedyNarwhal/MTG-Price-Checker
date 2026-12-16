from pathlib import Path
from unittest.mock import MagicMock

from mtg_price_checker.infra import chrome_launcher
from mtg_price_checker.infra.chrome_launcher import (
    build_chrome_args,
    cdp_status,
    close_managed_chrome,
    default_cdp_url,
    ensure_chrome_for_imaginaire,
    hide_window,
    show_window,
)


def test_default_cdp_url() -> None:
    assert default_cdp_url() == "http://127.0.0.1:9222"


def test_cdp_status_unreachable() -> None:
    status = cdp_status("http://127.0.0.1:1")
    assert status["reachable"] is False
    assert "error" in status


def test_ensure_chrome_reuses_reachable_cdp(monkeypatch) -> None:
    monkeypatch.setattr(
        chrome_launcher,
        "cdp_status",
        lambda cdp_url="http://127.0.0.1:9222": {
            "reachable": True,
            "cdp_url": cdp_url,
            "browser": "Chrome/test",
        },
    )

    def fail_launch(**_kwargs: object) -> dict[str, object]:
        raise AssertionError("should not launch")

    monkeypatch.setattr(chrome_launcher, "launch_chrome_for_imaginaire", fail_launch)

    session = ensure_chrome_for_imaginaire()
    assert session.launched_by_app is False
    assert session.cdp_url == "http://127.0.0.1:9222"


def test_ensure_chrome_launches_hidden_on_requested_port(monkeypatch) -> None:
    launches: list[dict[str, object]] = []
    monkeypatch.setattr(
        chrome_launcher,
        "cdp_status",
        lambda cdp_url="http://127.0.0.1:9222": {"reachable": False, "cdp_url": cdp_url},
    )
    monkeypatch.setattr(chrome_launcher, "wait_for_cdp", lambda *_a, **_k: {"reachable": True})

    def fake_launch(**kwargs: object) -> dict[str, object]:
        launches.append(kwargs)
        return {"chrome_path": "chrome.exe", "user_data_dir": "profile"}

    monkeypatch.setattr(chrome_launcher, "launch_chrome_for_imaginaire", fake_launch)

    session = ensure_chrome_for_imaginaire(cdp_url="http://127.0.0.1:9333")

    assert session.launched_by_app is True
    assert session.cdp_url == "http://127.0.0.1:9333"
    assert launches[0]["cdp_port"] == 9333
    assert launches[0]["hidden"] is True


def test_build_chrome_args_hidden_parks_window_off_screen() -> None:
    args = build_chrome_args(
        Path("chrome.exe"),
        cdp_port=9222,
        user_data_dir=Path("profile"),
        start_url="https://imaginaire.com/",
        hidden=True,
    )

    assert "--remote-debugging-port=9222" in args
    assert "--window-position=-32000,-32000" in args
    assert "--disable-backgrounding-occluded-windows" in args
    assert "--disable-background-timer-throttling" in args
    assert args[-1] == "https://imaginaire.com/"


def test_build_chrome_args_visible_has_no_window_position() -> None:
    args = build_chrome_args(
        Path("chrome.exe"),
        cdp_port=9222,
        user_data_dir=Path("profile"),
        start_url=None,
        hidden=False,
    )

    assert not any(arg.startswith("--window-position") for arg in args)


def _page_with_cdp_session() -> tuple[MagicMock, MagicMock]:
    page = MagicMock()
    session = MagicMock()
    session.send.side_effect = lambda method, params=None: (
        {"windowId": 7} if method == "Browser.getWindowForTarget" else {}
    )
    page.context.new_cdp_session.return_value = session
    return page, session


def _bounds_calls(session: MagicMock) -> list[dict[str, object]]:
    return [
        call.args[1]["bounds"]
        for call in session.send.call_args_list
        if call.args[0] == "Browser.setWindowBounds"
    ]


def test_show_window_moves_on_screen_and_focuses() -> None:
    page, session = _page_with_cdp_session()

    show_window(page)

    bounds = _bounds_calls(session)
    assert bounds[0] == {"windowState": "normal"}
    assert bounds[1]["left"] == 100
    assert bounds[1]["top"] == 100
    page.bring_to_front.assert_called_once()
    session.detach.assert_called_once()


def test_hide_window_moves_off_screen() -> None:
    page, session = _page_with_cdp_session()

    hide_window(page)

    bounds = _bounds_calls(session)
    assert bounds[-1]["left"] == -32000
    assert bounds[-1]["top"] == -32000


def test_close_managed_chrome_noop_without_process() -> None:
    result = close_managed_chrome()
    assert result["closed"] is False
    assert result["reason"] == "no_managed_chrome"
