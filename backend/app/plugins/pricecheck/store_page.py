"""The store's pages: home with a search box, and a results list."""

from __future__ import annotations

import re
from typing import Any

_READ_RESULTS = """() => {
  const none = document.querySelector('#no-results');
  const items = [...document.querySelectorAll('#results .product')].map(li => ({
    sku: li.dataset.sku || null,
    name: (li.querySelector('.name')?.textContent || '').trim(),
    price: (li.querySelector('.price')?.textContent || '').trim(),
    stock: (li.querySelector('.stock')?.textContent || '').trim(),
  }));
  return {listed: items.length > 0 || !!none, items};
}"""


def parse_price(text: str) -> float | None:
    """The first amount in a price label: '₹1,299' -> 1299.0, 'Rs. 349' -> 349.0."""
    match = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    return float(match.group(0).replace(",", "")) if match else None


_SHOWING_RESULTS_FOR = """(product) => {
  const listed = !!document.querySelector('#results .product, #no-results');
  const q = new URLSearchParams(location.search).get('q') || '';
  return listed && q.trim().toLowerCase() === product.trim().toLowerCase();
}"""


class StorePage:
    #: Milliseconds to wait for an element before the step fails.
    timeout_ms = 10_000

    def __init__(self, page: Any) -> None:
        self.page = page

    async def open(self, url: str) -> None:
        await self.page.goto(url)
        await self.page.locator("#search-input").wait(timeout=self.timeout_ms)

    async def search(self, product: str) -> None:
        await self.page.locator("#search-input").fill(product)
        await self.page.locator("#search button[type=submit]").click(timeout=self.timeout_ms)
        await self.page.locator("#results, #no-results").first().wait(timeout=self.timeout_ms)

    async def showing_results_for(self, product: str) -> bool:
        """The page lists the results of a search for ``product``."""
        return bool(await self.page.evaluate(_SHOWING_RESULTS_FOR, product))

    async def read_results(self) -> dict[str, Any]:
        raw = await self.page.evaluate(_READ_RESULTS)
        items = []
        for item in raw.get("items", []):
            items.append({
                "sku": item.get("sku"),
                "name": item.get("name", ""),
                "price": parse_price(item.get("price", "")),
                "in_stock": item.get("stock", "").lower() == "in stock",
            })
        return {"listed": bool(raw.get("listed")), "items": items}
