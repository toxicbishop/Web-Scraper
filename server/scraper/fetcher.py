import hashlib
import json
import random
import time
import os
from typing import Optional
from urllib.parse import urljoin, urlsplit, urlunsplit
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup

from scraper.security import validate_public_http_url
from scraper.throttle import wait_for_domain
from celery.exceptions import SoftTimeLimitExceeded

RATE_LIMIT_DELAY = float(os.getenv("RATE_LIMIT_DELAY", "1.5"))
MAX_REDIRECTS = 5

# Rotate through a small pool of real desktop UAs instead of one static string —
# a single hardcoded UA is itself a fingerprint.
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.3 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

# Launch args that hide the automation flag Playwright/Selenium set by default.
# Sites that fingerprint navigator.webdriver or CDP artifacts check for exactly this.
STEALTH_ARGS = ["--disable-blink-features=AutomationControlled"]


def _jitter(low: float = 0.8, high: float = 2.2):
    """Randomized delay so request timing doesn't look machine-regular."""
    time.sleep(random.uniform(low, high))


def _random_ua() -> str:
    return random.choice(USER_AGENTS)


def _attach_ssrf_guard(page) -> None:
    """Abort browser requests targeting non-HTTP(S) schemes or private/internal hosts."""
    def _handle_route(route):
        req_url = route.request.url
        scheme = urlsplit(req_url).scheme.lower()
        if scheme in ("data", "blob", "about"):
            route.continue_()
            return
        try:
            validate_public_http_url(req_url, resolve_dns=True)
            if route.request.is_navigation_request():
                wait_for_domain(req_url, RATE_LIMIT_DELAY)
        except (ValueError, RuntimeError):
            route.abort()
            return
        route.continue_()

    page.route("**/*", _handle_route)


def _build_item_url(base_url: str, current_url: str, idx: int) -> str:
    """Use navigated detail URL when changed; otherwise disambiguate modal/inline items with a fragment."""
    candidate = (current_url or "").strip()
    if candidate and candidate != base_url:
        return candidate
    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, f"item-{idx + 1}"))


# ── Standard single-page fetch (Playwright, stealth-aware) ─────────────────────

def fetch_page(url: str, selectors: Optional[dict[str, str]] = None) -> dict:
    final_url, html = fetch_browser_html(url)
    return parse_html(final_url, html, selectors=selectors)


def _browser_content(page):
    html = page.content()
    if len(html.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("Page exceeds the 2 MiB limit")
    return html


def fetch_browser_html(url: str):
    url = validate_public_http_url(url)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS)
        context = browser.new_context(
            user_agent=_random_ua(),
            viewport={
                "width": random.randint(1600, 1920),
                "height": random.randint(900, 1080),
            },
        )
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            page.goto(url, timeout=30000, wait_until="domcontentloaded")
            _jitter()
            html = _browser_content(page)
            final_url = page.url or url
        finally:
            browser.close()

    return final_url, html


def fetch_page_static(url: str, selectors: Optional[dict[str, str]] = None) -> dict:
    final_url, html = fetch_static_html(url)
    return parse_html(final_url, html, selectors=selectors)


def fetch_static_html(url: str, *, allow_redirect=None):
    import requests

    current_url = validate_public_http_url(url)

    headers = {"User-Agent": _random_ua()}
    response = None
    for _ in range(MAX_REDIRECTS + 1):
        wait_for_domain(current_url, RATE_LIMIT_DELAY)
        response = requests.get(current_url, headers=headers, timeout=15, allow_redirects=False, stream=True)
        try:
            if 300 <= response.status_code < 400 and "location" in response.headers:
                next_url = urljoin(current_url, response.headers["location"])
                if allow_redirect and not allow_redirect(next_url):
                    raise ValueError("Redirect leaves the crawl origin")
                current_url = validate_public_http_url(next_url)
                continue
            response.raise_for_status()
            mime = response.headers.get("Content-Type", "").split(";")[0].lower().strip()
            if mime and mime not in ("text/html", "application/xhtml+xml", "text/plain"):
                raise ValueError("Expected an HTML or text page")
            body = bytearray()
            for chunk in response.iter_content(65536):
                if len(body) + len(chunk) > 2 * 1024 * 1024:
                    raise ValueError("Page exceeds the 2 MiB limit")
                body.extend(chunk)
            return current_url, body.decode(response.encoding or "utf-8", errors="replace")
        finally:
            response.close()
    raise ValueError(f"Exceeded maximum redirects ({MAX_REDIRECTS})")


# ── Scroll-to-load (infinite-scroll feeds) ──────────────────────────────────────

def fetch_infinite_scroll(
    url: str,
    feed_selector: str = "body",
    max_scrolls: int = 10,
    scroll_pixels: int = 2000,
    selectors: Optional[dict[str, str]] = None,
    on_step=None,
) -> dict:
    """
    Repeatedly scrolls a feed container and waits for lazy-loaded content,
    stopping early once scroll height stops growing (nothing new loaded)
    or once max_scrolls is hit.
    """
    url = validate_public_http_url(url)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS)
        context = browser.new_context(user_agent=_random_ua())
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            page.goto(url, timeout=30000, wait_until="domcontentloaded")
            _jitter()

            last_height = 0
            for idx in range(max_scrolls):
                if on_step:
                    on_step("Scroll", idx + 1, max_scrolls)
                page.evaluate(
                    "([sel, px]) => { const el = document.querySelector(sel); if (el) el.scrollBy(0, px); }",
                    [feed_selector, scroll_pixels],
                )
                _jitter(1.0, 2.0)

                new_height = page.evaluate(
                    "(sel) => document.querySelector(sel)?.scrollHeight || 0",
                    feed_selector,
                )
                if new_height == last_height:
                    break  # nothing new loaded, stop early
                last_height = new_height

            html = _browser_content(page)
            final_url = page.url or url
        finally:
            browser.close()

    return parse_html(final_url, html, selectors=selectors)


# ── Click-through extraction (list view → detail panel) ────────────────────────

def fetch_with_click_through(
    url: str,
    item_selector: str,
    detail_wait_selector: str = "h1",
    max_items: int = 10,
    selectors: Optional[dict[str, str]] = None,
    on_step=None,
) -> list[dict]:
    """
    For sites where the list/summary view doesn't carry full data:
    click each item matching `item_selector`, wait for `detail_wait_selector`
    to appear, then parse whatever's on screen at that point.

    Generic version of the pattern (site-agnostic selectors passed in by the
    caller) rather than hardcoded to one site's DOM.
    """
    url = validate_public_http_url(url)
    results: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS)
        context = browser.new_context(user_agent=_random_ua())
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            page.goto(url, timeout=30000, wait_until="domcontentloaded")
            _jitter()

            for idx in range(max_items):
                items = page.query_selector_all(item_selector)
                if idx >= len(items):
                    break
                if on_step:
                    on_step("Item", idx + 1, min(max_items, len(items)))
                try:
                    items[idx].click()
                    page.wait_for_selector(detail_wait_selector, timeout=8000)
                    _jitter(1.0, 2.5)

                    html = _browser_content(page)
                    item_url = _build_item_url(url, page.url, idx)
                    parsed = parse_html(item_url, html, selectors=selectors)
                    if parsed:
                        results.append(parsed)
                except SoftTimeLimitExceeded:
                    raise
                except Exception:
                    if on_step:
                        on_step("Skipped item", idx + 1, min(max_items, len(items)))

                if page.url != url:
                    page.goto(url, timeout=30000, wait_until="domcontentloaded")
                    _jitter()
        finally:
            browser.close()

    return results


def parse_html(url: str, html: str, selectors: Optional[dict[str, str]] = None) -> dict:
    soup = BeautifulSoup(html, "lxml")

    title = soup.title.get_text(strip=True) if soup.title else ""

    meta_desc_tag = soup.find("meta", attrs={"name": "description"})
    meta_description = (
        (meta_desc_tag.get("content") or "").strip() if meta_desc_tag else ""
    )

    links: list[str] = []
    seen_links: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        try:
            resolved = urljoin(url, anchor["href"].strip())
        except ValueError:
            continue
        if urlsplit(resolved).scheme.lower() in ("http", "https") and resolved not in seen_links:
            seen_links.add(resolved)
            links.append(resolved)
            if len(links) >= 50:
                break

    fields: dict[str, object] = {}
    if selectors:
        for field_name, css_selector in selectors.items():
            key = (field_name or "").strip()
            sel = (css_selector or "").strip()
            if not key or not sel:
                continue
            try:
                matches = [el.get_text(separator=" ", strip=True) for el in soup.select(sel)]
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                matches = []
            matches = [m for m in matches if m]
            if not matches:
                fields[key] = None
            elif len(matches) == 1:
                fields[key] = matches[0]
            else:
                fields[key] = matches

    for tag in soup(["script", "style", "nav", "footer"]):
        tag.decompose()

    content = soup.get_text(separator=" ", strip=True)
    hash_input = content
    if fields:
        hash_input = f"{content}\n{json.dumps(fields, sort_keys=True)}"
    content_hash = hashlib.sha256(hash_input.encode()).hexdigest()

    extracted: dict[str, object] = {}
    if meta_description:
        extracted["meta_description"] = meta_description
    if links:
        extracted["links"] = links
    if fields:
        extracted["fields"] = fields

    return {
        "url": url,
        "title": title,
        "content": content[:50000],
        "content_hash": content_hash,
        "extracted_data": extracted or None,
    }
