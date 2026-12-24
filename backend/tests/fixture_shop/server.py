"""Offline fixture shop for the price-check plugin (M10).

A tiny synthetic store with a made-up catalogue. Pages:

    /                  home with the search box
    /search?q=...      results: name, price, stock per product

Nothing is copied from a real shop. Use ``FixtureShop`` (a context manager)
from tests, or ``python -m tests.fixture_shop`` from ``backend/`` by hand.
"""

from __future__ import annotations

import html
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SHOP_NAME = "FixtureMart"


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price: float
    in_stock: bool


CATALOGUE = (
    Product("FM-1001", "Aurora Electric Kettle 1.5L", 1299.0, True),
    Product("FM-1002", "Aurora Electric Kettle 1.7L", 1499.0, False),
    Product("FM-2001", "Nimbus Travel Backpack 30L", 2499.0, True),
    Product("FM-2002", "Nimbus Laptop Backpack 20L", 1899.0, True),
    Product("FM-3001", "Volt USB-C Cable 1m", 349.0, True),
    Product("FM-3002", "Volt USB-C Cable 2m", 449.0, True),
    Product("FM-3003", "Volt USB-C Fast Charger 30W", 999.0, False),
    Product("FM-4001", "Lumen Desk Lamp", 1799.0, True),
)


def search(query: str) -> list[Product]:
    words = [w for w in query.lower().split() if w]
    if not words:
        return []
    return [p for p in CATALOGUE if all(w in p.name.lower() for w in words)]


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{_e(title)}</title></head>
<body>
<header><a href="/">{SHOP_NAME}</a>
<form id="search" action="/search" method="get" role="search">
  <input id="search-input" name="q" aria-label="Search products" autocomplete="off">
  <button type="submit">Search</button>
</form></header>
<main>{body}</main>
</body></html>"""


def home() -> str:
    return _page(f"{SHOP_NAME} - Home", "<h1>Welcome to FixtureMart</h1>")


def results(query: str) -> str:
    found = search(query)
    if not found:
        body = f'<h1>Results for "{_e(query)}"</h1><p id="no-results">No products match your search.</p>'
    else:
        items = "\n".join(
            f'<li class="product" data-sku="{_e(p.sku)}">'
            f'<span class="name">{_e(p.name)}</span> '
            f'<span class="price">₹{p.price:,.0f}</span> '
            f'<span class="stock">{"In stock" if p.in_stock else "Out of stock"}</span></li>'
            for p in found
        )
        body = f'<h1>Results for "{_e(query)}"</h1><ul id="results">{items}</ul>'
    return _page(f"{query} - {SHOP_NAME}", body)


class FixtureShop:
    """The fixture shop on a local port, in a background thread."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.requests: list[str] = []
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server API)
                parts = urlsplit(self.path)
                shop.requests.append(self.path)
                if parts.path == "/":
                    status, body = 200, home()
                elif parts.path == "/search":
                    status, body = 200, results(parse_qs(parts.query).get("q", [""])[0])
                else:
                    status, body = 404, _page("Not found", "<h1>Not found</h1>")
                encoded = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: object) -> None:  # quiet
                pass

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server.daemon_threads = True

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> FixtureShop:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def main() -> None:  # pragma: no cover - manual use
    with FixtureShop(port=8766) as shop:
        print(f"Fixture shop on {shop.url}  (Ctrl+C to stop)")
        print(f"Run the backend with PRICECHECK_STORE_URL={shop.url}")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":  # pragma: no cover
    main()
