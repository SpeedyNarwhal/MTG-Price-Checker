from __future__ import annotations

import json
from http.cookiejar import Cookie, MozillaCookieJar
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from mtg_price_checker.infra.http_client import HttpClientConfig

_SKIP_BROWSER_COOKIE_NAMES = frozenset({"cf_clearance", "__cf_bm"})
_STEALTH_LAUNCH_ARGS = ("--disable-blink-features=AutomationControlled",)
_STEALTH_IGNORE_DEFAULT_ARGS = ("--enable-automation",)


class BrowserHttpClient:
    """Playwright-backed HTTP client for Shopify stores that block plain requests."""

    def __init__(self, config: HttpClientConfig | None = None) -> None:
        self._config = config or HttpClientConfig()
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None

    def get_text(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        referer: str | None = None,
        accept_json: bool = False,
    ) -> str:
        del accept_json
        return self._fetch(url, params=params, referer=referer)

    def get_json(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        referer: str | None = None,
    ) -> Any:
        return json.loads(self._fetch(url, params=params, referer=referer))

    def post_json(self, url: str, payload: dict[str, Any]) -> Any:
        self._ensure_page()
        response = self._page.request.post(
            url,
            data=json.dumps(payload),
            headers={"Content-Type": "application/json"},
            timeout=self._config.timeout_seconds * 1000,
        )

        if not response.ok:
            _raise_http_error(response.status, url)

        return response.json()

    def post_form(
        self,
        url: str,
        data: dict[str, str],
        *,
        referer: str | None = None,
    ) -> str:
        self._ensure_page()
        headers = {
            "Accept": "text/plain, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }
        if referer is not None:
            headers["Referer"] = referer

        response = self._page.request.post(
            url,
            form=data,
            headers=headers,
            timeout=self._config.timeout_seconds * 1000,
        )

        if not response.ok:
            _raise_http_error(response.status, url)

        return response.text()

    def close(self) -> None:
        if self._context is not None:
            self._context.close()
        if self._browser is not None:
            self._browser.close()
        if self._playwright is not None:
            self._playwright.stop()

        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _fetch(
        self,
        url: str,
        params: dict[str, str] | None = None,
        *,
        referer: str | None = None,
    ) -> str:
        if params:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urlencode(params)}"

        self._ensure_page()

        if referer is not None:
            self._page.set_extra_http_headers({"Referer": referer})

        response = self._page.request.get(url, timeout=self._config.timeout_seconds * 1000)

        if not response.ok:
            _raise_http_error(response.status, url)

        return response.text()

    def _ensure_page(self) -> None:
        if self._page is not None:
            return

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is required for browser-backed store requests. "
                "Install with: pip install mtg-price-checker[browser]"
            ) from exc

        self._playwright = sync_playwright().start()
        launch_kwargs = {
            "headless": self._config.browser_headless,
            "args": list(_STEALTH_LAUNCH_ARGS),
            "ignore_default_args": list(_STEALTH_IGNORE_DEFAULT_ARGS),
        }
        chromium = self._playwright.chromium
        try:
            self._browser = chromium.launch(channel="chrome", **launch_kwargs)
        except Exception:
            self._browser = chromium.launch(**launch_kwargs)

        self._context = self._browser.new_context(user_agent=self._config.user_agent)
        self._load_cookies_into_context()
        self._page = self._context.new_page()

    def _load_cookies_into_context(self) -> None:
        cookies_file = self._config.cookies_file
        if cookies_file is None or not cookies_file.exists():
            return

        playwright_cookies, _skipped = playwright_cookies_from_file(cookies_file)
        if playwright_cookies:
            self._context.add_cookies(playwright_cookies)


def playwright_cookies_from_file(cookies_file: Path) -> tuple[list[dict[str, Any]], int]:
    cookie_jar = MozillaCookieJar(str(cookies_file))
    cookie_jar.load(ignore_discard=True, ignore_expires=True)

    playwright_cookies: list[dict[str, Any]] = []
    skipped = 0

    for cookie in cookie_jar:
        if should_skip_browser_cookie(cookie):
            skipped += 1
            continue
        playwright_cookies.append(cookie_to_playwright_entry(cookie))

    return playwright_cookies, skipped


def should_skip_browser_cookie(cookie: Cookie) -> bool:
    # Cloudflare binds clearance to the browser that earned it; imported copies loop.
    return cookie.name in _SKIP_BROWSER_COOKIE_NAMES


def cookie_to_playwright_entry(cookie: Cookie) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": cookie.name,
        "value": cookie.value,
        "domain": cookie.domain,
        "path": cookie.path or "/",
    }
    if cookie.expires:
        entry["expires"] = int(cookie.expires)
    if cookie.secure:
        entry["secure"] = True
    return entry


def _raise_http_error(status_code: int, url: str) -> None:
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    raise requests.HTTPError(f"{status_code} Client Error for url: {url}", response=response)
