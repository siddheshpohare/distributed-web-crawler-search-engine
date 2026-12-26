"""
fetcher.py — HTTP fetcher.

Safety properties:
  * every URL (including each redirect hop) must pass the SSRF check
  * the content-type is checked BEFORE the body is downloaded
  * the body is streamed and cut off at MAX_BYTES
"""

from urllib.parse import urljoin

import httpx

from crawler.security import is_safe_url

DEFAULT_TIMEOUT = 10.0
MAX_BYTES = 2_000_000        # stop reading a page after ~2 MB
MAX_REDIRECTS = 5

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


def _get(url: str, timeout: float, require_html: bool, max_bytes: int) -> tuple[int | None, str | None]:
    current = url
    try:
        with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout,
                          follow_redirects=False) as client:
            for _ in range(MAX_REDIRECTS + 1):
                if not is_safe_url(current):
                    print(f"[FETCHER] Blocked unsafe URL {current}")
                    return None, None

                with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            return response.status_code, None
                        current = urljoin(current, location)
                        continue

                    status = response.status_code
                    if status >= 400:
                        if require_html:                       # a missing robots.txt is normal, not worth a log line
                            print(f"[FETCHER] HTTP error {status} for {current}")
                        return status, None
                    if require_html and "html" not in response.headers.get("content-type", "").lower():
                        return status, None        # not HTML: don't download the body

                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) >= max_bytes:
                            body = body[:max_bytes]
                            break
                    return status, bytes(body).decode(response.encoding or "utf-8", errors="replace")

            print(f"[FETCHER] Too many redirects for {url}")
            return None, None
    except httpx.TimeoutException:
        print(f"[FETCHER] Timeout fetching {current}")
    except httpx.RequestError as exc:
        print(f"[FETCHER] Network error fetching {current}: {exc}")
    return None, None


def fetch_page(url: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[int | None, str | None]:
    """GET an HTML page. Returns (status, html); html is None for errors and non-HTML."""
    return _get(url, timeout, require_html=True, max_bytes=MAX_BYTES)


def fetch_text(url: str, timeout: float = DEFAULT_TIMEOUT) -> tuple[int | None, str | None]:
    """GET any text resource (used for robots.txt). Capped at 500 KB."""
    return _get(url, timeout, require_html=False, max_bytes=500_000)
