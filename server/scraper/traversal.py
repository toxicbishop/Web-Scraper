"""Bounded traversal of HTML links. Never hand URL decisions to the browser."""
import re
from collections import deque
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from requests import RequestException

from scraper.fetcher import DocumentError, fetch_static_html, parse_html
from scraper.security import validate_public_http_url


def canonical(url):
    parts = urlsplit(validate_public_http_url(url, resolve_dns=False))
    if "\\" in parts.netloc or "@" in parts.netloc or "%" in parts.netloc:
        raise ValueError("Unexpected authority")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != (443 if parts.scheme == "https" else 80):
        host += f":{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))


def next_links(soup, selector):
    if selector:
        yield from soup.select(selector)
        return
    yield from soup.select('a[rel~="next" i][href], link[rel~="next" i][href]')
    for a in soup.find_all("a", href=True):
        label = a.get("aria-label") or a.get("title") or a.get_text(" ", strip=True)
        if re.fullmatch(r"(?:next(?:\s+page)?\s*)?(?:[›»→>]+)?", label.strip(), re.I) and label.strip():
            yield a
        elif "next" in a.get("class", []):
            yield a
    # A numbered paginator with the current page marked, but no "Next" link.
    current = soup.select_one('[aria-current="page"], .pagination .active')
    if current and current.get_text(strip=True).isdecimal():
        following = str(int(current.get_text(strip=True)) + 1)
        for a in current.find_all_next("a", href=True, limit=5):
            if a.get_text(strip=True) == following:
                yield a
                break


def traverse(url, mode, max_pages, max_depth, next_selector, selectors, report):
    start = canonical(url)
    origin = urlsplit(start)[:2]
    queue = deque([(start, 0)])
    scheduled, visited = {start}, set()

    def allowed(candidate):
        return urlsplit(canonical(candidate))[:2] == origin

    number = 0
    while queue and number < max_pages:
        current, depth = queue.popleft()
        if current in visited:
            continue
        visited.add(current)
        number += 1
        progress = 15 + 80 * (number - 1) // max_pages
        label = f"Page {number} of up to {max_pages}"
        if mode == "crawl":
            label += f" · depth {depth}"
        report("running", label, progress)
        try:
            final, html = fetch_static_html(current, allow_redirect=allowed)
            final = canonical(final)
        except (DocumentError, RequestException, ValueError, TimeoutError, LookupError) as exc:
            if number == 1:
                raise
            report("running", f"Could not fetch page {number} ({type(exc).__name__})", progress)
            continue
        if final != current and final in visited:
            continue
        visited.add(final)
        scheduled.add(final)
        yield parse_html(final, html, selectors), 15 + 80 * number // max_pages
        if number + len(queue) >= max_pages or (mode == "crawl" and depth >= max_depth):
            continue
        soup = BeautifulSoup(html, "lxml")
        base = soup.find("base", href=True)
        links = next_links(soup, next_selector) if mode == "pagination" else soup.find_all("a", href=True)
        for link in links:
            href = link.get("href", "").strip()
            if not href or href.startswith("#") or link.get("aria-disabled") == "true" or "download" in link.attrs:
                continue
            try:
                target = canonical(urljoin(urljoin(final, base["href"]) if base else final, href))
            except ValueError:
                continue
            if urlsplit(target)[:2] != origin:
                continue
            if target not in scheduled:
                scheduled.add(target)
                queue.append((target, depth + 1))
            if mode == "pagination" or number + len(queue) >= max_pages:
                break
