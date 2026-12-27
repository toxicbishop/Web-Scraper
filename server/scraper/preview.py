"""Return inert text and CSS paths only. The client never receives source markup."""
from collections import Counter

import soupsieve
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from scraper.fetcher import fetch_browser_html, fetch_static_html

IGNORED = {"script", "style", "template", "noscript", "iframe", "object", "svg", "canvas", "head"}
MAX_ELEMENTS = 150


def group_selector(tag):
    classes = tag.get("class") or []
    name = soupsieve.escape(tag.name)
    return name + "." + soupsieve.escape(classes[0]) if classes else name


def preview(url, browser=False):
    if browser:
        final, html = fetch_browser_html(url)
    else:
        final, html = fetch_static_html(url, bounded=True)
    if len(html) > 2 * 1024 * 1024:
        raise ValueError("Page exceeds the preview size limit")
    soup = BeautifulSoup(html, "lxml")
    ids = Counter(tag["id"] for tag in soup.find_all(id=True))
    # Bare tag selectors also match styled elements, and class order is irrelevant.
    groups = Counter()
    for tag in soup.find_all(True):
        name = soupsieve.escape(tag.name)
        groups[name] += 1
        for cls in set(tag.get("class") or []):
            groups[name + "." + soupsieve.escape(cls)] += 1
    elements = []
    truncated = False

    def walk(parent, path, depth):
        nonlocal truncated
        positions = Counter()
        for tag in parent.children:
            if not isinstance(tag, Tag):
                continue
            positions[tag.name] += 1
            if (tag.name in IGNORED or tag.has_attr("hidden") or tag.get("aria-hidden") == "true"):
                continue
            if len(elements) >= MAX_ELEMENTS or depth > 40:
                truncated = True
                return
            group = group_selector(tag)
            ident = tag.get("id")
            if ident and ids[ident] == 1:
                selector = "#" + soupsieve.escape(ident)
            elif groups[group] == 1:
                selector = group
            else:
                selector = f"{path} > {soupsieve.escape(tag.name)}:nth-of-type({positions[tag.name]})"
            if len(selector) > 1024 or len(group) > 1024:
                truncated = True
                continue
            direct = any(isinstance(node, NavigableString) and not isinstance(node, Comment)
                         and node.strip() for node in tag.children)
            if direct or tag.name in ("a", "button", "h1", "h2", "h3", "li", "p", "td"):
                text = tag.get_text(" ", strip=True)
                if text:
                    elements.append({"tag": tag.name, "text": text[:240], "selector": selector,
                                     "group_selector": group, "group_count": groups[group]})
            walk(tag, selector, depth + 1)

    walk(soup, "", 0)
    return {"url": final, "elements": elements, "truncated": truncated}
