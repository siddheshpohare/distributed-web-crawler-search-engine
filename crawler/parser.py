"""
parser.py — HTML Link Extractor (Phase 1)

Takes raw HTML and the URL it was fetched from, then returns
a list of absolute, normalized URLs found in <a href> tags.

URL normalisation lives in crawler/urls.py (lower-cased host, no fragments,
  no tracking params, ...). Links to binary files (.pdf, .png, ...) are dropped.

In later phases this module will also extract the page title,
headings, and body text for the indexing pipeline.
"""

from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from crawler.urls import has_binary_extension, normalize_url

MAX_CONTENT_CHARS = 200_000   # cap stored/indexed text per page


@dataclass
class ParsedPage:
    title: str | None
    text: str
    links: list[str]


def _normalize(url: str, base_url: str) -> str | None:
    """Resolve `url` against `base_url`, canonicalise it, drop non-HTML targets."""
    normalized = normalize_url(urljoin(base_url, url))
    if normalized is None or has_binary_extension(normalized):
        return None
    return normalized


def _links(soup: BeautifulSoup, base_url: str) -> list[str]:
    seen: set[str] = set()
    links: list[str] = []
    for tag in soup.find_all("a", href=True):
        raw_href = tag["href"].strip()
        if not raw_href:
            continue
        normalized = _normalize(raw_href, base_url)
        if normalized is not None and normalized not in seen:
            seen.add(normalized)
            links.append(normalized)
    return links


def parse_page(html: str, base_url: str) -> ParsedPage:
    """Parse the HTML once and return title, visible text and outgoing links."""
    soup = BeautifulSoup(html, "html.parser")
    links = _links(soup, base_url)

    title = soup.title.get_text(strip=True) if soup.title else None
    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()
    text = " ".join(soup.get_text(separator=" ").split())[:MAX_CONTENT_CHARS]
    return ParsedPage(title=title or None, text=text, links=links)


def extract_title(html: str) -> str | None:
    """Extract the <title> text (kept for Phase 1 callers)."""
    return parse_page(html, "http://invalid/").title


def extract_links(html: str, base_url: str) -> list[str]:
    """Return deduplicated, normalised absolute links (kept for Phase 1 callers)."""
    return _links(BeautifulSoup(html, "html.parser"), base_url)
