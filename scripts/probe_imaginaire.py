from __future__ import annotations

import argparse
import time
from pathlib import Path

from mtg_price_checker.domain.requested_card import RequestedCard
from mtg_price_checker.infra.imaginaire_http_client import ImaginaireHttpClient
from mtg_price_checker.services.price_checker import choose_lowest_in_stock_quote
from mtg_price_checker.stores.imaginaire import ImaginaireStoreAdapter

DEFAULT_CARDS = ["Sol Ring", "Arcane Signet", "Counterspell"]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "End-to-end Imaginaire check: hidden Chrome, Cloudflare clearance, "
            "deck builder search, parsed NM prices."
        ),
    )
    parser.add_argument("cards", nargs="*", default=DEFAULT_CARDS, help="Card names to look up.")
    parser.add_argument(
        "--browser-cdp-url",
        default=None,
        help="Attach to this Chrome DevTools URL instead of starting a hidden Chrome.",
    )
    parser.add_argument(
        "--browser-profile-dir",
        type=Path,
        default=None,
        help="Chrome user-data directory (default: ~/.mtg-chrome-profile).",
    )
    args = parser.parse_args()

    client = ImaginaireHttpClient(args.browser_cdp_url, profile_dir=args.browser_profile_dir)
    adapter = ImaginaireStoreAdapter(http_client=client)
    cards = [RequestedCard(input_name=name, normalized_name=name) for name in args.cards]

    started = time.monotonic()
    try:
        adapter.preload_cards(cards)
    finally:
        client.close()
    print(f"Searched {len(cards)} card(s) in {time.monotonic() - started:.1f}s")

    for card in cards:
        best = choose_lowest_in_stock_quote(card, adapter.search_card(card))
        if best is None:
            print(f"  {card.normalized_name}: no NM in-stock copy")
        else:
            print(
                f"  {card.normalized_name}: ${best.price_cad} ({best.set_name}) {best.product_url}"
            )


if __name__ == "__main__":
    main()
