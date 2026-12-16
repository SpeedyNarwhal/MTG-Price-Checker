from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from mtg_price_checker.infra import imaginaire_http_client as module
from mtg_price_checker.infra.chrome_launcher import ChromeSession
from mtg_price_checker.infra.imaginaire_http_client import ImaginaireHttpClient

DECK_URL = "https://imaginaire.com/fr/magic/constructeur-de-deck.html"
RESULTS_URL = "https://imaginaire.com/fr/magic/recherche-avancee/resultatsDeckBuilder.html"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _state(**overrides: Any) -> dict[str, Any]:
    state = {
        "url": DECK_URL,
        "readyState": "complete",
        "challenge": False,
        "deckBuilderReady": True,
        "listings": 0,
        "summaries": 0,
    }
    state.update(overrides)
    return state


class FakePage:
    def __init__(self, state_fn: Callable[["FakePage"], dict[str, Any]]) -> None:
        self.url = DECK_URL
        self.state_fn = state_fn
        self.submitted: list[str] = []
        self.gotos: list[str] = []
        self.listings_html = "<li class='card-listing'>Sol Ring</li>"
        self.swallow_submits = 0

    def evaluate(self, script: str, arg: Any = None) -> Any:
        if script is module._PAGE_STATE_JS:
            state = self.state_fn(self)
            self.url = state["url"]
            return state
        if script is module._SUBMIT_DECK_JS:
            self.submitted.append(arg)
            if self.swallow_submits:
                self.swallow_submits -= 1
            else:
                self.url = RESULTS_URL
            return True
        if script is module._EXTRACT_LISTINGS_JS:
            return self.listings_html
        raise AssertionError(f"unexpected script: {script[:40]}")

    def goto(self, url: str, **_kwargs: Any) -> None:
        self.gotos.append(url)
        self.url = url


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(module.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(module.time, "sleep", fake.sleep)
    return fake


@pytest.fixture
def window_calls(monkeypatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(module.chrome_launcher, "show_window", lambda _page: calls.append("show"))
    monkeypatch.setattr(module.chrome_launcher, "hide_window", lambda _page: calls.append("hide"))
    return calls


def _client(page: FakePage, *, launched_by_app: bool = True) -> ImaginaireHttpClient:
    client = ImaginaireHttpClient()
    client._page = page
    client._session = ChromeSession(
        cdp_url="http://127.0.0.1:9222", launched_by_app=launched_by_app
    )
    return client


def _results_ready(page: FakePage, *, listings: int) -> dict[str, Any]:
    if page.url == RESULTS_URL:
        return _state(
            url=RESULTS_URL, deckBuilderReady=False, listings=listings, summaries=listings
        )
    return _state()


def test_auto_pass_never_shows_window(clock, window_calls) -> None:
    page = FakePage(lambda p: _results_ready(p, listings=2))
    client = _client(page)

    html = client.fetch_deck_builder_html(["Sol Ring", "Arcane Signet"])

    assert "Sol Ring" in html
    assert page.submitted == ["sol ring\narcane signet"]
    assert window_calls == []


def test_challenge_shows_window_then_hides_after_solve(clock, window_calls) -> None:
    statuses: list[str] = []

    def state_fn(p: FakePage) -> dict[str, Any]:
        if clock.now < 30:
            return _state(challenge=True, deckBuilderReady=False)
        return _results_ready(p, listings=1)

    page = FakePage(state_fn)
    client = _client(page)

    client.ensure_cloudflare_cleared(status_callback=statuses.append)

    assert window_calls == ["show", "hide"]
    assert any("human check" in message for message in statuses)
    assert client._cleared is True


def test_attached_chrome_is_never_moved(clock, window_calls) -> None:
    def state_fn(p: FakePage) -> dict[str, Any]:
        if clock.now < 30:
            return _state(challenge=True, deckBuilderReady=False)
        return _state()

    client = _client(FakePage(state_fn), launched_by_app=False)

    client.ensure_cloudflare_cleared(status_callback=lambda _m: None)

    assert window_calls == []


def test_unsolved_challenge_raises_and_hides_window(clock, window_calls) -> None:
    page = FakePage(lambda _p: _state(challenge=True, deckBuilderReady=False))
    client = _client(page)

    with pytest.raises(RuntimeError, match="not solved"):
        client.ensure_cloudflare_cleared(status_callback=lambda _m: None)

    assert window_calls == ["show", "hide"]


def test_challenge_on_results_reclears_and_retries_once(clock, window_calls) -> None:
    attempts = {"results": 0}

    def state_fn(p: FakePage) -> dict[str, Any]:
        if p.url == RESULTS_URL:
            attempts["results"] += 1
            if len(p.submitted) == 1:
                return _state(url=RESULTS_URL, challenge=True, deckBuilderReady=False)
            return _state(url=RESULTS_URL, deckBuilderReady=False, listings=1, summaries=1)
        return _state()

    page = FakePage(state_fn)
    client = _client(page)

    html = client.fetch_deck_builder_html(["Sol Ring"])

    assert "Sol Ring" in html
    assert len(page.submitted) == 2
    assert DECK_URL in page.gotos


def test_swallowed_submit_click_is_retried_once(clock, window_calls) -> None:
    page = FakePage(lambda p: _results_ready(p, listings=1))
    page.swallow_submits = 1
    client = _client(page)

    html = client.fetch_deck_builder_html(["Sol Ring"])

    assert "Sol Ring" in html
    assert len(page.submitted) == 2
    assert clock.now >= module._RESUBMIT_AFTER_SECONDS


def test_results_accepted_when_site_omits_cards(clock, window_calls) -> None:
    page = FakePage(lambda p: _results_ready(p, listings=1))
    client = _client(page)

    client.fetch_deck_builder_html(["Sol Ring", "Not A Real Card"])

    assert clock.now >= module._RESULTS_STABLE_SECONDS


def test_close_stops_chrome_only_when_launched(monkeypatch) -> None:
    closed: list[bool] = []
    monkeypatch.setattr(module.chrome_launcher, "close_managed_chrome", lambda: closed.append(True))

    launched = _client(FakePage(lambda _p: _state()), launched_by_app=True)
    launched._playwright = MagicMock()
    launched.close()
    assert closed == [True]
    assert launched._page is None

    attached = _client(FakePage(lambda _p: _state()), launched_by_app=False)
    attached._playwright = MagicMock()
    attached.close()
    assert closed == [True]
