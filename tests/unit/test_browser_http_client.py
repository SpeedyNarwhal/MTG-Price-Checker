from mtg_price_checker.infra.browser_http_client import playwright_cookies_from_file


def test_playwright_cookies_from_file_skips_cloudflare_cookies(tmp_path) -> None:
    cookies_file = tmp_path / "cookies.txt"
    cookies_file.write_text(
        "\n".join(
            [
                "# Netscape HTTP Cookie File",
                "www.danireon.com\tFALSE\t/\tFALSE\t1797284698\tsession\tabc",
                ".danireon.com\tTRUE\t/\tTRUE\t1797284695\tcf_clearance\tabc",
                ".danireon.com\tTRUE\t/\tTRUE\t1797284695\t__cf_bm\tdef",
            ]
        ),
        encoding="utf-8",
    )

    cookies, skipped = playwright_cookies_from_file(cookies_file)

    assert skipped == 2
    assert cookies == [
        {
            "name": "session",
            "value": "abc",
            "domain": "www.danireon.com",
            "path": "/",
            "expires": 1797284698,
        }
    ]
