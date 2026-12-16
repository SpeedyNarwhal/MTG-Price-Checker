from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mtg_price_checker.infra import chrome_launcher
from mtg_price_checker.infra.chrome_launcher import DECK_BUILDER_URL, ChromeSession

StatusCallback = Callable[[str], None]

_AUTO_CLEAR_TIMEOUT_SECONDS = 20.0
_MANUAL_CLEAR_TIMEOUT_SECONDS = 600.0
_POLL_SECONDS = 0.5
_NAVIGATION_TIMEOUT_MS = 60_000
_RESULTS_BASE_TIMEOUT_SECONDS = 30.0
_RESULTS_TIMEOUT_SECONDS_PER_CARD = 1.5
# Summaries fill in all at once after the listings finish streaming, and the site
# silently drops unknown names; a quiet DOM for this long means the page is done.
_RESULTS_STABLE_SECONDS = 8.0
_RESUBMIT_AFTER_SECONDS = 10.0

_DECK_BUILDER_URL_FRAGMENT = "constructeur-de-deck"
_RESULTS_URL_FRAGMENT = "resultatsdeckbuilder"

_PAGE_STATE_JS = """
() => {
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden"
      && style.display !== "none";
  };
  const widgets = document.querySelectorAll(
    'iframe[src*="challenges.cloudflare"], #cf-turnstile, .cf-turnstile, #challenge-form'
  );
  const interstitial = /just a moment|un instant|attention required/i.test(document.title);
  const listings = [...document.querySelectorAll("li.card-listing")];
  const summaries = listings.filter((li) => {
    const spans = li.querySelectorAll("div.magicdecklist div.listinfo span");
    return spans.length >= 2 && spans[1].textContent.trim() !== "";
  }).length;
  const send2 = document.querySelector("#send2");
  // Cloudflare Rocket Loader swallows the submit click until its deferred scripts run.
  const handlersBlocked = (send2?.getAttribute("onclick") || "").includes("__cfRLUnblockHandlers")
    && !window.__cfRLUnblockHandlers;
  return {
    url: location.href,
    readyState: document.readyState,
    challenge: interstitial || [...widgets].some(visible),
    deckBuilderReady: !!send2 && !!document.querySelector("textarea")
      && document.readyState === "complete" && !handlersBlocked,
    listings: listings.length,
    summaries,
  };
}
"""

_SUBMIT_DECK_JS = """
(cardText) => {
  const textarea = document.querySelector("textarea");
  textarea.value = cardText;
  textarea.dispatchEvent(new Event("input", { bubbles: true }));
  const condition = document.querySelector('select[name="condition"]');
  if (condition) condition.value = "NM";
  document.querySelector("#send2").click();
  return true;
}
"""

_EXTRACT_LISTINGS_JS = """
() => [...document.querySelectorAll("li.card-listing")].map((el) => el.outerHTML).join("")
"""


class CloudflareChallengeError(RuntimeError):
    pass


class ImaginaireHttpClient:
    """Drives Imaginaire's deck builder in a Chrome window kept off-screen.

    Cloudflare blocks every non-browser request, and the results route only answers
    real form navigations, so the deck list is submitted from page JavaScript and the
    results are read back from the DOM. The window is shown only when Cloudflare
    asks for a human check.
    """

    def __init__(
        self,
        cdp_url: str | None = None,
        *,
        profile_dir: Path | None = None,
        auto_clear_timeout_seconds: float = _AUTO_CLEAR_TIMEOUT_SECONDS,
        manual_clear_timeout_seconds: float = _MANUAL_CLEAR_TIMEOUT_SECONDS,
    ) -> None:
        self._cdp_url = cdp_url
        self._profile_dir = profile_dir
        self._auto_clear_timeout_seconds = auto_clear_timeout_seconds
        self._manual_clear_timeout_seconds = manual_clear_timeout_seconds
        self._session: ChromeSession | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None
        self._cleared = False

    def ensure_cloudflare_cleared(self, *, status_callback: StatusCallback | None = None) -> None:
        if self._cleared:
            return

        report = status_callback or _report_to_stderr
        page = self._ensure_page(report)

        if not self._is_on(page, _DECK_BUILDER_URL_FRAGMENT):
            self._navigate(page, DECK_BUILDER_URL)

        if self._wait_until_deck_builder_ready(page, self._auto_clear_timeout_seconds):
            self._cleared = True
            return

        launched_hidden = self._session is not None and self._session.launched_by_app
        if launched_hidden:
            chrome_launcher.show_window(page)
        report("Cloudflare wants a human check: solve it in the Chrome window...")

        try:
            if not self._wait_until_deck_builder_ready(page, self._manual_clear_timeout_seconds):
                raise RuntimeError(
                    "Cloudflare challenge was not solved in time. Retry the run and complete "
                    "the check in the Chrome window."
                )
        finally:
            if launched_hidden:
                chrome_launcher.hide_window(page)

        report("Cloudflare cleared.")
        self._cleared = True

    def fetch_deck_builder_html(
        self,
        card_names: list[str],
        *,
        status_callback: StatusCallback | None = None,
    ) -> str:
        """Return the concatenated `li.card-listing` HTML for one deck-builder search."""
        names = [name.strip().lower() for name in card_names if name.strip()]
        if not names:
            return ""

        try:
            return self._submit_and_capture(names, status_callback)
        except CloudflareChallengeError:
            self._cleared = False
            return self._submit_and_capture(names, status_callback)

    def close(self) -> None:
        try:
            if self._playwright is not None:
                self._playwright.stop()
        finally:
            if self._session is not None and self._session.launched_by_app:
                chrome_launcher.close_managed_chrome()
            self._session = None
            self._playwright = None
            self._browser = None
            self._page = None
            self._cleared = False

    def _submit_and_capture(
        self,
        names: list[str],
        status_callback: StatusCallback | None,
    ) -> str:
        self.ensure_cloudflare_cleared(status_callback=status_callback)
        page = self._page

        if not self._is_on(page, _DECK_BUILDER_URL_FRAGMENT):
            self._navigate(page, DECK_BUILDER_URL)
            if not self._wait_until_deck_builder_ready(page, self._auto_clear_timeout_seconds):
                raise CloudflareChallengeError("Deck builder is behind a Cloudflare challenge.")

        card_text = "\n".join(names)
        page.evaluate(_SUBMIT_DECK_JS, card_text)
        return self._wait_for_results(page, expected=len(names), card_text=card_text)

    def _wait_for_results(self, page: Any, *, expected: int, card_text: str) -> str:
        started = time.monotonic()
        timeout = _RESULTS_BASE_TIMEOUT_SECONDS + _RESULTS_TIMEOUT_SECONDS_PER_CARD * expected
        deadline = started + timeout
        last_key: tuple[int, int] | None = None
        last_change = started
        resubmitted = False

        while time.monotonic() < deadline:
            time.sleep(_POLL_SECONDS)
            state = self._page_state(page)
            if state is None:
                continue
            if not self._url_has(state["url"], _RESULTS_URL_FRAGMENT):
                stuck = time.monotonic() - started >= _RESUBMIT_AFTER_SECONDS
                if stuck and not resubmitted and state["deckBuilderReady"]:
                    resubmitted = True
                    page.evaluate(_SUBMIT_DECK_JS, card_text)
                continue
            if state["challenge"]:
                raise CloudflareChallengeError("Deck builder results are behind a challenge.")

            key = (state["listings"], state["summaries"])
            now = time.monotonic()
            if key != last_key:
                last_key = key
                last_change = now

            if state["readyState"] != "complete" or state["listings"] == 0:
                continue
            all_summarized = state["listings"] >= expected and state["summaries"] > 0
            if all_summarized and now - last_change >= _POLL_SECONDS * 2:
                return page.evaluate(_EXTRACT_LISTINGS_JS)
            if now - last_change >= _RESULTS_STABLE_SECONDS:
                return page.evaluate(_EXTRACT_LISTINGS_JS)

        state = self._page_state(page)
        if state is not None and state["listings"] > 0:
            return page.evaluate(_EXTRACT_LISTINGS_JS)
        raise RuntimeError("Imaginaire deck builder results did not appear in time.")

    def _wait_until_deck_builder_ready(self, page: Any, timeout_seconds: float) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while True:
            state = self._page_state(page)
            if state is not None and state["deckBuilderReady"] and not state["challenge"]:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(_POLL_SECONDS)

    def _page_state(self, page: Any) -> dict[str, Any] | None:
        try:
            return page.evaluate(_PAGE_STATE_JS)
        except Exception:
            # Execution context is torn down mid-navigation (form submit, CF redirect).
            return None

    def _ensure_page(self, report: StatusCallback) -> Any:
        if self._page is not None:
            return self._page

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is required for Imaginaire. "
                "Install with: pip install mtg-price-checker[browser]"
            ) from exc

        self._session = chrome_launcher.ensure_chrome_for_imaginaire(
            cdp_url=self._cdp_url,
            profile_dir=self._profile_dir,
        )
        if self._session.launched_by_app:
            report("Started hidden Chrome for Imaginaire.")
        else:
            report(f"Using existing Chrome at {self._session.cdp_url}.")

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.connect_over_cdp(self._session.cdp_url)
        context = (
            self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        )
        self._page = _pick_deck_builder_page(context)
        return self._page

    def _navigate(self, page: Any, url: str) -> None:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=_NAVIGATION_TIMEOUT_MS)
        except Exception:
            # A Cloudflare interstitial can interrupt the load; readiness polling decides.
            pass

    def _is_on(self, page: Any, fragment: str) -> bool:
        return self._url_has(page.url, fragment)

    @staticmethod
    def _url_has(url: str, fragment: str) -> bool:
        return fragment in url.lower()


def _pick_deck_builder_page(context: Any) -> Any:
    for page in context.pages:
        if _DECK_BUILDER_URL_FRAGMENT in page.url.lower():
            return page
    pages = context.pages
    return pages[0] if pages else context.new_page()


def _report_to_stderr(message: str) -> None:
    print(message, file=sys.stderr)
