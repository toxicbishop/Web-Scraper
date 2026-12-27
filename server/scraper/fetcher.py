import random
import time
import os
from typing import Optional
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from playwright.sync_api import Error as BrowserError, sync_playwright
from bs4 import BeautifulSoup
import soupsieve

from scraper.content import content_digest
from scraper.security import validate_public_http_url
from scraper.transport import public_get
from scraper.browser_proxy import public_proxy
from scraper.throttle import wait_for_domain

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
PROXY_ARGS = ["--proxy-bypass-list=<-loopback>", "--disable-quic",
              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]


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


class DocumentError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"HTTP {status} loading page")
        self.status = status


class _BrowserDocument:
    """Track the main document even when a click or page script navigates."""
    def __init__(self, page):
        self.page = page
        self.status = None
        page.on("response", self._observe)

    def _observe(self, response):
        if response.request.is_navigation_request() and response.frame == self.page.main_frame:
            self.status = response.status

    def check(self):
        if self.status is not None and self.status >= 400:
            raise DocumentError(self.status)

    def load(self, url):
        response = self.page.goto(url, timeout=30000, wait_until="domcontentloaded")
        if response is not None:
            self.status = response.status
        self.check()
        _jitter()

    def content(self):
        html = self.page.content()
        self.check()
        if len(html.encode("utf-8")) > 2 * 1024 * 1024:
            raise ValueError("Page exceeds the 2 MiB limit")
        return html


def _build_item_url(base_url: str, current_url: str, idx: int, item_id=None) -> str:
    """Use navigated detail URL when changed; otherwise disambiguate modal/inline items with a fragment."""
    candidate = (current_url or "").strip()
    if candidate and candidate != base_url:
        return candidate
    parts = urlsplit(base_url)
    identity = "id-" + quote(item_id, safe="") if item_id else str(idx + 1)
    prefix = parts.fragment + "-" if parts.fragment else ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, f"{prefix}item-{identity}"))


# ── Standard single-page fetch (Playwright, stealth-aware) ─────────────────────

def fetch_page(url: str, selectors: Optional[dict[str, str]] = None) -> dict:
    final_url, html = fetch_browser_html(url)
    return parse_html(final_url, html, selectors=selectors)


def fetch_browser_html(url: str):
    url = validate_public_http_url(url)

    with sync_playwright() as p, public_proxy() as proxy:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS + PROXY_ARGS,
                                    proxy={"server": proxy, "bypass": "<-loopback>"})
        context = browser.new_context(
            service_workers="block",
            user_agent=_random_ua(),
            viewport={
                "width": random.randint(1600, 1920),
                "height": random.randint(900, 1080),
            },
        )
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            document = _BrowserDocument(page)
            document.load(url)
            html = document.content()
            final_url = page.url or url
        finally:
            browser.close()

    return final_url, html


def fetch_page_static(url: str, selectors: Optional[dict[str, str]] = None) -> dict:
    final_url, html = fetch_static_html(url)
    return parse_html(final_url, html, selectors=selectors)


def fetch_static_html(url: str, *, allow_redirect=None):
    current_url = validate_public_http_url(url)

    headers = {"User-Agent": _random_ua()}
    response = None
    for _ in range(MAX_REDIRECTS + 1):
        wait_for_domain(current_url, RATE_LIMIT_DELAY)
        response = public_get(current_url, headers=headers, timeout=15, stream=True)
        try:
            if 300 <= response.status_code < 400 and "location" in response.headers:
                next_url = urljoin(current_url, response.headers["location"])
                if allow_redirect and not allow_redirect(next_url):
                    raise ValueError("Redirect leaves the crawl origin")
                current_url = validate_public_http_url(next_url)
                continue
            if response.status_code >= 400:
                raise DocumentError(response.status_code)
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
    stopping after repeated stable observations at the bottom or at max_scrolls.
    """
    url = validate_public_http_url(url)

    with sync_playwright() as p, public_proxy() as proxy:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS + PROXY_ARGS,
                                    proxy={"server": proxy, "bypass": "<-loopback>"})
        context = browser.new_context(user_agent=_random_ua(), service_workers="block")
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            document = _BrowserDocument(page)
            document.load(url)
            previous = None
            stable = 0
            scroll = """([sel, px]) => {
                const el = sel === 'body' || sel === 'html'
                    ? document.scrollingElement : document.querySelector(sel);
                if (!el) return null;
                if (px) el.scrollBy(0, px);
                const bottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 1;
                return [bottom, el.scrollHeight, el.scrollTop, bottom ? el.textContent.length : 0];
            }"""
            for idx in range(max_scrolls):
                if on_step:
                    on_step("Scroll", idx + 1, max_scrolls)
                if page.evaluate(scroll, [feed_selector, scroll_pixels]) is None:
                    raise ValueError("Feed selector did not match a scrollable element")
                _jitter(1.0, 2.0)
                current = page.evaluate(scroll, [feed_selector, 0])
                document.check()
                stable = stable + 1 if current and current[0] and current == previous else 0
                if stable >= 2:
                    break
                previous = current

            html = document.content()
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

    with sync_playwright() as p, public_proxy() as proxy:
        browser = p.chromium.launch(headless=True, args=STEALTH_ARGS + PROXY_ARGS,
                                    proxy={"server": proxy, "bypass": "<-loopback>"})
        context = browser.new_context(user_agent=_random_ua(), service_workers="block")
        page = context.new_page()
        _attach_ssrf_guard(page)

        try:
            document = _BrowserDocument(page)
            document.load(url)
            last_error = None
            used = set()
            for idx in range(max_items):
                items = page.query_selector_all(item_selector)
                document.check()
                # Reading the list also processes any redirects queued during loading.
                list_url = page.url
                if idx >= len(items):
                    break
                if on_step:
                    on_step("Item", idx + 1, min(max_items, len(items)))
                try:
                    item = items[idx]
                    item_id = (item.get_attribute("data-id") or item.get_attribute("data-item-id")
                               or item.get_attribute("id"))
                    item.click()
                    document.check()
                    page.wait_for_selector(detail_wait_selector, timeout=8000)
                    _jitter(1.0, 2.5)

                    html = document.content()
                    item_url = _build_item_url(list_url, page.url, idx, item_id)
                    if item_url in used and page.url == list_url:
                        item_url = _build_item_url(list_url, page.url, idx)
                    parsed = parse_html(item_url, html, selectors=selectors)
                    if item_url not in used:
                        results.append(parsed)
                        used.add(item_url)
                except (DocumentError, BrowserError, ValueError) as exc:
                    last_error = exc
                    if on_step:
                        reason = str(exc) if isinstance(exc, DocumentError) else type(exc).__name__
                        on_step(f"Skipped item ({reason})", idx + 1, min(max_items, len(items)))

                if page.url != list_url:
                    document.load(list_url)
                elif idx + 1 < min(max_items, len(items)):
                    modal = page.locator('dialog:modal, [role="dialog"][aria-modal="true"]:visible')
                    if modal.count():
                        page.keyboard.press("Escape")
                        if modal.count():
                            document.load(list_url)
            if not results and last_error is not None:
                raise last_error
        finally:
            browser.close()

    return results


def compile_fields(selectors):
    compiled = {}
    for name, selector in (selectors or {}).items():
        key = name.strip()
        if not key:
            raise ValueError("Field names cannot be blank.")
        if key in compiled:
            raise ValueError(f"Duplicate field name: {key}.")
        try:
            compiled[key] = soupsieve.compile(selector.strip())
        except (ValueError, soupsieve.SelectorSyntaxError, NotImplementedError) as exc:
            raise ValueError(f"Invalid CSS selector for field '{key}'.") from exc
    return compiled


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
    for key, selector in compile_fields(selectors).items():
        texts = (el.get_text(separator=" ", strip=True) for el in selector.iselect(soup))
        matches = [text for text in texts if text]
        fields[key] = matches[0] if len(matches) == 1 else matches or None

    for tag in soup(["script", "style", "nav", "footer"]):
        tag.decompose()

    content = soup.get_text(separator=" ", strip=True)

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
        "content": content,
        "content_hash": content_digest(content, fields),
        "extracted_data": extracted or None,
    }
